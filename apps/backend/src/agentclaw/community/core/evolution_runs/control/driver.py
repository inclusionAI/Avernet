"""Pre-stage frozen files for both consumers and fork evaluations without a sandbox."""

import json
import logging
import time
from dataclasses import replace
from uuid import uuid4

from agentclaw.community.core.evolution_runs.mount_driver import (
    MountRunDriver,
    MountRunState,
)

from ..protocols import dispatch_rows
from . import bot_profiles, datasets, feedback, receipts, scoring
from .experience_dataset import (
    SnapshotStore,
    experience_root,
    snapshot_key,
    stage_experience,
)
from .objects import digest, encode, require, safe_path, segment
from .protocols import Failure
from .repositories import verified_patches
from .snapshots import check_evaluation_pins, resolve_job


class ApiMountDriver(MountRunDriver):
    def __init__(
        self, *, journal, snapshot_store: SnapshotStore | None = None, **kwargs
    ):
        super().__init__(**kwargs)
        self.journal = journal
        self._snapshots = self._store if snapshot_store is None else snapshot_store

    @property
    def supports_start_recovery(self):
        return isinstance(self._store, SnapshotStore)

    def _start_fork(self, spec, payload, now):
        ts = time.time() if now is None else now
        if not payload.get("recover_start") or not self.supports_start_recovery:
            return self._fork(spec, payload, ts)
        key = spec.run_oss_prefix() + "/host/evaluation-start"
        raw = self._store.read_bytes(key + ".json")
        if raw is not None:
            state = MountRunState.from_dict(json.loads(raw))
            require(
                state.run_id == spec.run_id
                and state.phase == "eval_queued"
                and state.eval_deadline_ts == state.deadline_ts
                and (spec.paired_bot_eval or state.request_sha256),
                "invalid_evaluation_receipt",
            )
            return state
        token = uuid4().hex.encode()
        self._store.create_once(key + ".intent", token)
        if self._store.read_bytes(key + ".intent") != token:
            return MountRunState(run_id=spec.run_id, phase="pending", deadline_ts=0)
        state = self._fork(spec, payload, ts)
        self._store.create_once(key + ".json", encode(state.to_dict()))
        return state

    def _payload(self, spec):
        row = self.journal.get(spec.scope, spec.run_id)
        require(row and row["state"] == "running", "stale_run", Failure.CONFLICT)
        return row["payload"]

    def _export_experience(self, spec, input_dir):
        payload = self._payload(spec)
        api = payload["spec"].get("api") or {}
        if not api.get("experience_version"):
            return super()._export_experience(spec, input_dir)
        require(
            self._experience_exporter is not None,
            "experience_unavailable",
            Failure.UNAVAILABLE,
        )
        if api.get("legacy_history") and not api.get("experience_root"):
            root = experience_root(payload, spec.run_id)
            # A successor that started on a legacy bridge must continue per-run
            # export even if this worker now has atomic storage.
            if root != spec.run_id or not isinstance(self._snapshots, SnapshotStore):
                key = snapshot_key(api, root)
                if (
                    self._snapshots.read_bytes(key) is None
                    and self._snapshots.read_bytes(key + ".manifest") is None
                ):
                    return super()._export_experience(spec, input_dir)
        stage_experience(
            self._snapshots, self._experience_exporter, spec, payload, input_dir
        )

    def start_strategy(self, spec, *, now=None, prior_evaluation=None):
        p = self._payload(spec)
        api = p["spec"].get("api")
        if not api:
            return super().start_strategy(
                spec, now=now, prior_evaluation=prior_evaluation
            )
        if p["spec"].get("bot_experience") and p["spec"].get("bot_eval_cases"):
            require(
                not bot_profiles.disabled_at_execution(self._store, p["spec"]),
                "profile_disabled",
                Failure.CONFLICT,
            )
        if api.get("parent_run_id"):
            return self._start_fork(spec, p, now)
        if api.get("snapshot_request") and not spec.repo_pins:
            ts = time.time() if now is None else now
            deadline = (p.get("mount_state") or {}).get("deadline_ts", ts + 900)
            if ts >= deadline:
                raise ValueError("snapshot_timeout")
            pins, deadline = resolve_job(self._store, spec, api, deadline, ts)
            if not pins:
                return MountRunState(
                    run_id=spec.run_id, phase="snapshot_pending", deadline_ts=deadline
                )
            repos = {
                name: spec.pinned_repo(name, sha)
                for name, sha in (pin.split("=") for pin in pins)
            }
            if api.get("required_pins"):
                check_evaluation_pins(
                    api["required_pins"], {k: v["sha"] for k, v in repos.items()}
                )
            self._check_baseline(spec, repos)
            return MountRunState(
                run_id=spec.run_id,
                phase="snapshot_ready",
                deadline_ts=deadline,
                frozen_repos=repos,
            )
        if api.get("required_pins"):
            check_evaluation_pins(
                api["required_pins"], dict(pin.split("=", 1) for pin in spec.repo_pins)
            )
        if spec.baseline:
            self._check_baseline(spec, self._freeze_repos(spec))
        # Recover a lost SQL acknowledgement before restaging any mutable files.
        guarded = p.get("recover_start") and self.supports_start_recovery
        launch = spec.run_oss_prefix() + "/host/strategy-start"
        if guarded:
            raw = self._store.read_bytes(launch + ".json")
            if raw is not None:
                state = MountRunState.from_dict(json.loads(raw))
                require(
                    state.run_id == spec.run_id
                    and state.phase == "strategy_running"
                    and state.sandbox_id
                    and state.ownership.get("rsi_run") == spec.run_id,
                    "invalid_launch_receipt",
                )
                return state
            if self._store.read_bytes(launch + ".intent") is not None:
                # An in-flight CREATE cannot safely be repeated. Keep polling its
                # receipt under the original journal deadline.
                return MountRunState(run_id=spec.run_id, phase="pending", deadline_ts=0)
        root = f"rsi/registry/{segment(api['environment'])}/control/{segment(api['tenant'])}/{segment(api['owner'])}/blobs/"
        for entry in api["manifest"]:
            data = self._store.read_bytes(root + segment(entry["sha256"]))
            require(
                data is not None
                and len(data) == entry["size"]
                and digest(data) == entry["sha256"],
                "input_changed",
                Failure.CONFLICT,
            )
            key = spec.run_oss_prefix() + "/input/" + safe_path(entry["path"])
            self._store.write_bytes(key, data)
            require(
                self._store.read_bytes(key) == data,
                "input_delivery_failed",
                Failure.UNAVAILABLE,
            )
        if model := api.get("strategy_model"):
            key = spec.run_oss_prefix() + "/input/strategy-model.json"
            pin = encode({"model": model})
            self._store.write_bytes(key, pin)
            require(
                self._store.read_bytes(key) == pin,
                "input_delivery_failed",
                Failure.UNAVAILABLE,
            )
        datasets.verify(self._store, api.get("dataset"))
        if ref := api.get("feedback"):
            summary = feedback.stage(self._store, spec, ref, journal=self.journal)
            inputs = {"feedback_sha256": ref["sha256"]}
            if api.get("inherit_candidate"):
                name = (
                    "candidate_genome_sha256"
                    if spec.bot_experience
                    else "candidate_diffs_sha256"
                )
                inputs[name] = feedback.stage_candidate(
                    self._store, self.journal, spec, p, summary
                )
            spec = replace(
                spec,
                archive_inputs={
                    **spec.archive_inputs,
                    **inputs,
                },
            )
        if guarded:
            intent = uuid4().hex.encode()
            self._store.create_once(launch + ".intent", intent)
            if self._store.read_bytes(launch + ".intent") != intent:
                return MountRunState(run_id=spec.run_id, phase="pending", deadline_ts=0)
        state = super().start_strategy(spec, now=now, prior_evaluation=None)
        if guarded:
            self._store.create_once(launch + ".json", encode(state.to_dict()))
        return state

    @staticmethod
    def _check_baseline(spec, frozen):
        if spec.baseline:
            require(
                spec.baseline["pins"] == {k: v["sha"] for k, v in frozen.items()}
                and spec.conditions_sha256 == spec.baseline["conditions_sha256"],
                "baseline_snapshot_mismatch",
                Failure.CONFLICT,
            )

    def _fork(self, spec, p, ts):
        options = p["spec"]["api"].get("scoring")
        mode = scoring.MODE if options else "paired"
        root = spec.run_oss_prefix()
        frozen = p["source_frozen"]
        self._check_baseline(spec, frozen)
        if spec.paired_bot_eval:
            parent = segment(p["spec"]["api"]["parent_run_id"])
            paths = [
                "input/parent_genome/manifest.json",
                "input/parent_genome/owner.json",
                "output/candidate/genome_patch.json",
            ]
            # Multi-asset forks load immutable revision bytes and verify the full text manifest.
            if not p["spec"]["bot_experience"].get("allowed_genes"):
                paths.append("input/parent_genome/files/persona/SOUL.md")
            for path in paths:
                data = self._store.read_bytes(f"rsi/runs/{parent}/{path}")
                require(data is not None, "missing_candidate", Failure.CONFLICT)
                if path.startswith("output/"):
                    require(
                        p["candidate"]["patch_sha256"].removeprefix("sha256:")
                        == digest(data),
                        "candidate_changed",
                        Failure.CONFLICT,
                    )
                self._store.write_bytes(root + "/" + path, data)
        else:
            patches = verified_patches(p["repo_patches"], frozen)
            request = {
                "io_mode": "mount_v1",
                "run_id": spec.run_id,
                "attempt": 1,
                "evaluator_ref": spec.evaluator_ref,
                "benchmark_mode": mode,
                "conditions_sha256": spec.conditions_sha256,
                "frozen_repos": frozen,
                "repo_patches": patches,
                "output_prefix": root + "/eval/output",
                "strategy_output_prefix": root + "/output",
            }
            if options:
                request.update(options)
            if spec.baseline:
                request["baseline"] = spec.baseline
            self._store.write_bytes(root + "/eval/request.json", encode(request))
        state = MountRunState(
            run_id=spec.run_id,
            phase="eval_queued",
            deadline_ts=ts + spec.eval_timeout_s,
            frozen_repos=frozen,
            benchmark_mode=mode,
            eval_deadline_ts=ts + spec.eval_timeout_s,
        )
        return self._notify(spec, state)

    def _job_key(self, rid):
        raise NotImplementedError(
            "Evaluation dispatch requires a deployment-specific job destination"
        )

    def _notify(self, spec, state):
        if state.phase == "eval_queued" and not spec.paired_bot_eval:
            raw = self._store.read_bytes(spec.run_oss_prefix() + "/eval/request.json")
            require(raw, "missing_request", Failure.UNAVAILABLE)
            self._store.write_bytes(
                self._job_key(spec.run_id),
                encode(
                    {
                        "run_id": spec.run_id,
                        "request_sha256": digest(raw),
                        "deadline": state.eval_deadline_ts,
                    }
                ),
            )

            return replace(state, request_sha256=digest(raw))
        return state

    def poll_strategy(self, state, spec, *, now=None):
        payload = self._payload(spec)
        api = payload["spec"].get("api")
        if api and api["mode"] == "strategy_only":
            spec = replace(spec, params=spec.params | {"analysis_only": True})
        result = super().poll_strategy(state, spec, now=now)
        if api and api.get("scoring"):
            next_state, settlement = result
            if (
                next_state.phase == "completed"
                and settlement
                and settlement.repo_patches
            ):
                return self._fork(
                    spec,
                    payload
                    | {
                        "repo_patches": [p.to_json() for p in settlement.repo_patches],
                        "source_frozen": next_state.frozen_repos,
                    },
                    time.time() if now is None else now,
                ), settlement
            return result
        if api and api["mode"] == "strategy_only":
            # An executor with different evaluation defaults must never cause a
            # profile-less job to be published.
            if result[0].phase == "eval_queued":
                return replace(
                    result[0],
                    phase="completed",
                    eval_deadline_ts=None,
                    benchmark_mode=None,
                ), result[1]
        elif api:
            return self._notify(spec, result[0]), result[1]
        return result

    def poll_evaluation(self, state, spec, repo_patches, *, now=None):
        if spec.baseline:
            root = spec.run_oss_prefix() + "/eval/"
            published = self._store.read_bytes(root + "output/result.json")
            raw = self._store.read_bytes(root + "baseline-check.json")
            if raw is not None:
                proof = json.loads(raw)
                require(
                    proof.get("request_sha256")
                    == digest(self._store.read_bytes(root + "request.json"))
                    and proof.get("status") == "verified"
                    and proof.get("scores_sha256") == spec.baseline["scores_sha256"],
                    "baseline_identity_mismatch",
                    Failure.CONFLICT,
                )
            elif published is not None:
                raise ValueError("baseline_proof_missing")
            elif (
                state.eval_deadline_ts is None
                or (time.time() if now is None else now) < state.eval_deadline_ts
            ):
                return state, None
            else:
                return replace(
                    state, phase="failed", error="eval_deadline_exceeded"
                ), None
        poll = super().poll_evaluation
        if spec.paired_bot_eval:
            return poll(state, spec, repo_patches, now=now)
        payload = self._payload(spec)
        api = payload["spec"].get("api")
        if not api:
            return poll(state, spec, repo_patches, now=now)
        if state.request_sha256 is None:
            state = receipts.recover_dispatch(
                self._store, self._job_key(spec.run_id), state, spec, payload, now
            )
            if state.request_sha256 is None:
                return state, None
        require(state.request_sha256, "evaluation_request_changed")
        return receipts.settle(
            self._store,
            spec,
            state,
            payload,
            now,
            lambda: poll(state, spec, repo_patches, now=now),
            repo_patches=repo_patches,
        )

    def reap_failed(self, scope):
        # When a poll raises before the normal destroy, the loop journals the
        # last strategy checkpoint as failed. Reconcile it under the scope
        # lease. Neither the caller nor any file supplied by a Bot chooses sid.
        _, rows = self.journal.page(scope, 1, 20)
        for row in rows:
            p = row["payload"]
            mount = p.get("mount_state") or {}
            ownership = mount.get("ownership") or {}
            sid = mount.get("sandbox_id")
            if (
                row["state"] not in ("failed", "expired", "cancelled")
                or not (p.get("spec") or {}).get("api")
                or mount.get("phase") != "strategy_running"
                or not sid
                or ownership.get("rsi_run") != row["id"]
                or ownership.get("rsi_stage") != "strategy"
                or not ownership.get("rsi_assignment")
            ):
                continue
            key = f"rsi/runs/{segment(row['id'])}/cleanup/sandbox.json"
            try:
                if self._store.read_bytes(key):
                    continue
                if self._sandbox.poll(sid, ownership)["status"] != "DESTROYED":
                    self._sandbox.collect_and_destroy(sid, ownership)
                self._store.write_bytes(
                    key, encode({"sandbox_id": sid, "status": "destroyed"})
                )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "rsi_cleanup_pending run=%s error=%s", row["id"], type(exc).__name__
                )

    def cancel_pending(self, scope):
        # Called under the same scope lease as start/poll. Cancelling by
        # replacing the row during start could lose the ARCA ownership receipt.
        for row in dispatch_rows(self.journal, scope):
            p = row["payload"]
            if row["state"] != "running" or not (p.get("spec") or {}).get("api"):
                continue
            rid = row["id"]
            state = p.get("mount_state") or {}
            if not self._store.read_bytes(f"rsi/runs/{rid}/cancel.json"):
                api = p["spec"]["api"]
                # A previous consumer can leave a verified patch parked at the
                # evaluation checkpoint. Recover under the scope lease, never
                # through a GET or by rewriting a terminal result.
                if (
                    api.get("mode")
                    == api.get("request", {}).get("execution_mode")
                    == "strategy_only"
                    and not api.get("parent_run_id")
                    and "evaluation" not in api["request"]
                    and p.get("phase") == state.get("phase") == "eval_queued"
                    and not state.get("sandbox_id")
                    and (p.get("repo_patches") or p.get("candidate"))
                    and p["spec"].get("eval_timeout_s") == 0
                    and not self._store.read_bytes(self._job_key(rid))
                ):
                    settled = state | {
                        "phase": "completed",
                        "benchmark_mode": None,
                        "eval_deadline_ts": None,
                    }
                    return self.journal.move(
                        row,
                        "completed",
                        p | {"phase": "completed", "mount_state": settled},
                    )
                continue
            if state.get("phase") == "strategy_running" and state.get("sandbox_id"):
                self._sandbox.collect_and_destroy(
                    state["sandbox_id"], state["ownership"]
                )
            return self.journal.move(row, "cancelled", p | {"phase": "cancelled"})
        return None
