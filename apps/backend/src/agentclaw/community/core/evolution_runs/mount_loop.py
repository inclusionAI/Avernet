"""Durable control-plane loop for ``mount_v1`` runs backed by ``RunJournal``.

Drives the full ``mount_v1`` lifecycle (``pending`` -> ``strategy_running`` ->
``eval_queued`` -> ``await_human_pr_approval`` / ``completed`` / ``failed``)
using existing ``ac_evolution_run`` rows without storing any secrets or
outbound credential rules in the database.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from avernet_evolution.core.evolution_strategy.models import RepoPatch
from avernet_evolution.core.evolution_verify.rsi_gate import (
    BenchmarkMode,
    PromotionAction,
    PromotionCeiling,
)

from agentclaw.community.core.evolution_runs.control import (
    bot_feedback,
    bot_profiles,
    receipts,
    rounds,
)
from agentclaw.community.core.evolution_runs.control.datasets import archive_inputs
from agentclaw.community.core.evolution_runs.control.rounds import finish_round, is_loop
from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
)
from agentclaw.community.core.evolution_runs.mount_driver import (
    MountRunDriver,
    MountRunSpec,
    MountRunState,
    ObjectStoreBridgeProtocol,
)
from agentclaw.community.core.evolution_runs.mount_run_coordinator import (
    EvaluationSettlement,
)
from agentclaw.community.core.evolution_runs.protocols import (
    RunConflict,
    RunJournal,
    dispatch_rows,
    key,
)

_MAX_REPORT_BYTES = 64 * 1024


@dataclass(frozen=True)
class MountRunSubmission:
    """Serializable request to enqueue one ``mount_v1`` evolution run."""

    scope: str
    profile: str
    strategy_ref: str
    strategy_image: str
    evaluator_ref: str
    oss_mount_id: str
    operator: str = "system"
    shared_remote_dir: str = "/rsi/shared"
    runs_remote_root: str = "/rsi/runs"
    plugin_remote_dir: str | None = None
    plugin_sha256: str | None = None
    repo_allowlist: tuple[str, ...] = ()
    repo_pins: tuple[str, ...] = ()
    params: dict[str, Any] = field(default_factory=dict)
    requested_mode: str = BenchmarkMode.AFTER_ONLY.value
    conditions_sha256: str = ""
    ceiling: str = PromotionCeiling.NONE.value
    allowed_outbound_domains: tuple[str, ...] = ()
    runtime_overlay_rel_dir: str | None = None
    runtime_overlay_sha256: str | None = None
    env_vars: dict[str, str] = field(default_factory=dict)
    bot_experience: dict[str, Any] | None = None
    max_wall_clock_s: int = 3600
    eval_timeout_s: int = 21600
    auto_bootstrap: bool = True
    bot_eval_cases: tuple[dict[str, Any], ...] = ()
    max_rounds: int = 1
    max_no_improve_rounds: int = 2

    def to_payload_spec(self) -> dict[str, Any]:
        if self.max_rounds < 1:
            raise ValueError("max_rounds must be >= 1")
        if self.max_no_improve_rounds < 1:
            raise ValueError("max_no_improve_rounds must be >= 1")
        return {
            "scope": self.scope,
            "profile": self.profile,
            "strategy_ref": self.strategy_ref,
            "strategy_image": self.strategy_image,
            "evaluator_ref": self.evaluator_ref,
            "oss_mount_id": self.oss_mount_id,
            "operator": self.operator,
            "shared_remote_dir": self.shared_remote_dir,
            "runs_remote_root": self.runs_remote_root,
            "plugin_remote_dir": self.plugin_remote_dir,
            "plugin_sha256": self.plugin_sha256,
            "repo_allowlist": list(self.repo_allowlist),
            "repo_pins": list(self.repo_pins),
            "params": dict(self.params),
            "requested_mode": self.requested_mode,
            "conditions_sha256": self.conditions_sha256,
            "ceiling": self.ceiling,
            "allowed_outbound_domains": list(self.allowed_outbound_domains),
            "runtime_overlay_rel_dir": self.runtime_overlay_rel_dir,
            "runtime_overlay_sha256": self.runtime_overlay_sha256,
            "env_vars": dict(self.env_vars),
            "bot_experience": dict(self.bot_experience)
            if self.bot_experience is not None
            else None,
            "max_wall_clock_s": self.max_wall_clock_s,
            "eval_timeout_s": self.eval_timeout_s,
            "auto_bootstrap": self.auto_bootstrap,
            **({"bot_eval_cases": list(self.bot_eval_cases)} if self.bot_eval_cases else {}),
            "max_rounds": self.max_rounds,
            "max_no_improve_rounds": self.max_no_improve_rounds,
        }


def _spec_from_payload(
    run_id: str,
    spec_data: dict[str, Any],
    *,
    outbound_operation_rule: dict[str, Any] | None = None,
) -> MountRunSpec:
    bot_exp_raw = spec_data.get("bot_experience")
    bot_exp = (
        BotExperienceSnapshotSpec(**bot_exp_raw)
        if isinstance(bot_exp_raw, dict)
        else None
    )
    return MountRunSpec(
        archive_inputs=archive_inputs((spec_data.get("api") or {}).get("dataset")),
        scope=str(spec_data["scope"]),
        run_id=run_id,
        profile=str(spec_data["profile"]),
        strategy_ref=str(spec_data["strategy_ref"]),
        strategy_image=str(spec_data["strategy_image"]),
        evaluator_ref=str(spec_data["evaluator_ref"]),
        oss_mount_id=str(spec_data["oss_mount_id"]),
        shared_remote_dir=str(spec_data.get("shared_remote_dir") or "/rsi/shared"),
        runs_remote_root=str(spec_data.get("runs_remote_root") or "/rsi/runs"),
        plugin_remote_dir=spec_data.get("plugin_remote_dir"),
        plugin_sha256=spec_data.get("plugin_sha256"),
        repo_allowlist=tuple(spec_data.get("repo_allowlist") or ()),
        repo_pins=tuple(spec_data.get("repo_pins") or ()),
        pinned_snapshot=bool(spec_data.get("api") and spec_data.get("repo_pins")),
        repo_sources={
            row["name"]: hashlib.sha256(row["repository"].encode()).hexdigest()
            for row in ((spec_data.get("api") or {}).get("snapshot_request") or {}).get("targets", [])
        },
        baseline=(spec_data.get("api") or {}).get("baseline"),
        params=dict(spec_data.get("params") or {}),
        # Independent scores bypass the comparison planner. Only the API
        # driver dispatches them, after candidate verification.
        requested_mode=None
        if (spec_data.get("api") or {}).get("scoring")
        else BenchmarkMode(
            str(spec_data.get("requested_mode") or BenchmarkMode.AFTER_ONLY.value)
        ),
        conditions_sha256=str(spec_data.get("conditions_sha256") or ""),
        ceiling=PromotionCeiling(
            str(spec_data.get("ceiling") or PromotionCeiling.NONE.value)
        ),
        allowed_outbound_domains=tuple(
            spec_data.get("allowed_outbound_domains") or ()
        ),
        outbound_operation_rule=outbound_operation_rule,
        runtime_overlay_rel_dir=spec_data.get("runtime_overlay_rel_dir"),
        runtime_overlay_sha256=spec_data.get("runtime_overlay_sha256"),
        env_vars=dict(spec_data.get("env_vars") or {}),
        bot_experience=bot_exp,
        paired_bot_eval=bool(spec_data.get("bot_eval_cases")),
        max_wall_clock_s=int(spec_data.get("max_wall_clock_s") or 3600),
        eval_timeout_s=int(spec_data.get("eval_timeout_s") or 21600),
        auto_bootstrap=bool(spec_data.get("auto_bootstrap", True)),
    )


def _bot_review(
    spec: MountRunSpec,
    payload: dict[str, Any],
    settlement: EvaluationSettlement,
    store: ObjectStoreBridgeProtocol | None,
) -> dict[str, Any]:
    """Require the host's journaled pair and evidence before offering human review."""
    report, gate = settlement.comparison, settlement.gate
    pair = payload.get("bot_eval_pair") or {}
    count = len(payload["spec"]["bot_eval_cases"])
    if (
        not report
        or not gate
        or store is None
        or payload.get("repo_patches")
        or report.comparison_mode != "paired"
        or report.comparison_id != f"baas-eval-{spec.run_id}"
        or report.conditions_sha256 != spec.conditions_sha256
        or report.scheduled != count
        or not count
        or report.model_dump(mode="json") != payload.get("comparison")
        or not payload.get("evidence")
    ):
        raise ValueError("unverified Bot evaluation pair")
    for path, digest in payload["evidence"].items():
        raw = store.read_bytes(f"{spec.run_oss_prefix()}/eval/output/{path}")
        if not raw or "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("Bot evaluation evidence changed")
    parent, child = pair["parent"], pair["candidate"]
    for attribute in ("tag", "binding_id", "device_sha256", "revision"):
        if (
            not parent.get(attribute)
            or not child.get(attribute)
            or parent[attribute] == child[attribute]
        ):
            raise ValueError("missing or shared Bot evaluation identity")
    passed = gate.verdict.value == "PASS"
    sessions = set()
    for role, arm in (("parent", parent), ("candidate", child)):
        if (
            arm["revision"] != payload.get(f"{role}_revision")
            or len(arm["cases"]) != count
        ):
            raise ValueError("Bot evaluation revision or case count mismatch")
        for index, case in enumerate(arm["cases"]):
            if case.get("case_id") != parent["cases"][index].get("case_id"):
                raise ValueError("unpaired Bot evaluation cases")
            session = case.get("session_sha256")
            if passed and (
                not session
                or session in sessions
                or type(case.get("passed")) is not bool
            ):
                raise ValueError("incomplete paired Bot evaluation")
            sessions.add(session)
    improved = (
        passed
        and report.in_scope_resolved_delta > 0
        and all(c["passed"] for c in child["cases"])
    )
    return {
        "phase": "await_human_approval" if passed else "evaluation_blocked",
        "recommendation": "review_improvement" if improved else "hold",
        "promotion": {
            "action": (
                PromotionAction.MANUAL_APPROVAL_REQUIRED
                if passed
                else PromotionAction.DO_NOT_PROMOTE
            ).value,
            "reasons": list(gate.reasons),
            "auto_apply": False,
            "auto_merge": False,
        },
    }


def _read_optional_report_md(
    store: ObjectStoreBridgeProtocol | None, spec: MountRunSpec
) -> str | None:
    if store is None:
        return None
    raw = store.read_bytes(f"{spec.run_oss_prefix()}/output/artifacts/report.md")
    if not raw:
        return None
    return raw[:_MAX_REPORT_BYTES].decode("utf-8", errors="replace")


def _patches_from_payload(payload: dict[str, Any]) -> tuple[RepoPatch, ...]:
    items = payload.get("repo_patches") or []
    patches: list[RepoPatch] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        patches.append(
            RepoPatch(
                repo=str(item["repo"]),
                base_sha=str(item["base_sha"]),
                unified_diff=str(item["unified_diff"]),
                changed_paths=tuple(item["changed_paths"]),
                rationale=str(item["rationale"]),
                evidence=tuple(item.get("evidence") or ()),
                bundle_sha256=item.get("bundle_sha256"),
            )
        )
    return tuple(patches)


def enqueue_mounted(
    journal: RunJournal,
    spec: dict[str, Any],
    submission_key: str,
    fingerprint: str,
    loop_key: str,
    *,
    extra: dict[str, Any] | None = None,
    grace_seconds: int = 300,
) -> str:
    """Persist one frozen submission, with optional evidence from a parent candidate."""
    payload = {
        "io_mode": "mount_v1",
        "phase": "pending",
        "spec": spec,
        "recover_start": bool(spec.get("api")),
        "operator": spec["operator"],
        "loop_key": loop_key,
        "round_index": 1,
        "consecutive_no_improve": 0,
    }
    if extra:
        if extra.keys() - {"repo_patches", "candidate", "source_frozen"}:
            raise ValueError("unexpected evaluation evidence")
        payload.update(extra)
    seconds = max(60, spec["max_wall_clock_s"] + spec["eval_timeout_s"] + grace_seconds)
    return journal.submit(spec["scope"], submission_key, fingerprint, payload, seconds)


class MountRunLoopService:
    """Control-plane state machine for async ``mount_v1`` runs over ``RunJournal``."""

    def __init__(
        self,
        journal: RunJournal,
        *,
        evaluation_profiles: Mapping[str, dict] | None = None,
        track_draft: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._journal = journal
        self._evaluation_profiles = evaluation_profiles or {}
        self._track_draft = track_draft

    def submit(self, submission: MountRunSubmission, *, request_key: str) -> str:
        """Idempotently enqueue a new ``mount_v1`` run in ``ac_evolution_run``."""

        spec_dict = submission.to_payload_spec()
        submission_key = key(submission.scope, submission.operator, request_key)
        fingerprint = key(spec_dict)
        prior = self._journal.replay(submission_key, fingerprint)
        if prior is not None:
            return prior
        return enqueue_mounted(self._journal, spec_dict, submission_key, fingerprint, request_key)

    def get(self, scope: str, run_id: str) -> dict[str, Any] | None:
        return self._journal.get(scope, run_id)

    def list_runs(
        self, scope: str, *, page: int = 1, size: int = 20
    ) -> tuple[int, list[dict[str, Any]]]:
        return self._journal.page(scope, page, size)

    def record_human_review(
        self,
        scope: str,
        run_id: str,
        *,
        operator: str,
        decision: Literal["approve", "reject"],
        reason: str,
    ) -> dict[str, Any]:
        """Atomically record one human L0 approval/rejection decision."""

        if not reason.strip():
            raise ValueError("review reason must not be empty")
        row = self._journal.get(scope, run_id)
        if row is None or row["payload"].get("io_mode") != "mount_v1":
            raise KeyError(f"mount_v1 run not found: {scope}/{run_id}")
        payload = row["payload"]
        if payload.get("spec") and is_loop(payload):
            raise ValueError(
                "review an automatic loop through the candidate-bound review API"
            )
        if (payload.get("spec") or {}).get("bot_eval_cases") and (
            payload.get("phase") != "await_human_approval"
            or (payload.get("gate") or {}).get("verdict") != "PASS"
        ):
            raise ValueError("Bot evaluation is not awaiting human approval")
        review_doc = {
            "operator": operator,
            "decision": decision,
            "reason": reason.strip(),
            "at": datetime.now(UTC).isoformat(),
        }
        return self._journal.record_review(row, review_doc)

    def step_scope(
        self,
        scope: str,
        *,
        driver: MountRunDriver,
        store: ObjectStoreBridgeProtocol | None = None,
        outbound_rule_builder: Callable[[dict[str, Any]], dict[str, Any] | None]
        | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Advance at most one active or queued ``mount_v1`` run in ``scope``."""

        ts = time.time() if now is None else now

        # 1. First advance any already-running mount_v1 run in this scope.
        rows = dispatch_rows(self._journal, scope)
        for row in rows:
            payload = row.get("payload") or {}
            if row.get("state") == "running" and payload.get("io_mode") == "mount_v1":
                if payload.get("phase") in ("snapshot_pending", "snapshot_ready") or (
                    payload.get("phase") == "pending" and payload.get("recover_start")
                ):
                    if (
                        payload["phase"] == "pending"
                        and getattr(driver, "supports_start_recovery", False)
                        is not True
                    ):
                        return self._fail_safe(row, payload, "unconfirmed_launch")
                    return self._start_claimed(
                        row,
                        driver=driver,
                        outbound_rule_builder=outbound_rule_builder,
                        prior_evaluation=None,
                        now=ts,
                    )
                return self._advance_running(row, driver=driver, store=store, now=ts)

        # 2. Otherwise claim the oldest queued run (if it is mount_v1).
        queued_rows = self._journal.list_states(scope, ("queued",), size=20)
        for row in reversed(queued_rows):
            payload = row.get("payload") or {}
            if payload.get("io_mode") == "mount_v1":
                claimed = self._journal.claim(scope)
                if claimed is None or claimed["payload"].get("io_mode") != "mount_v1":
                    return None
                # Evaluation feedback keeps the recent any-state window; claim()
                # mutates only state and fence, so reading it after the claim
                # is equivalent to the pre-claim snapshot page() produced.
                _, recent = self._journal.page(scope, 1, 20)
                if claimed["payload"]["spec"].get("api"):
                    prior_eval = None
                elif claimed["payload"]["spec"].get("bot_experience"):
                    # Never pass a different target's judgments to the strategy.
                    parent = claimed["payload"].get("parent_run_id")
                    prior_eval = self._latest_evaluation_feedback([r for r in recent if r["id"] == parent])
                else:
                    prior_eval = self._latest_evaluation_feedback(recent)
                return self._start_claimed(
                    claimed,
                    driver=driver,
                    outbound_rule_builder=outbound_rule_builder,
                    prior_evaluation=prior_eval,
                    now=ts,
                )
        return None

    @staticmethod
    def _latest_evaluation_feedback(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        history: list[dict[str, Any]] = []
        for row in rows:
            payload = row.get("payload") or {}
            if payload.get("io_mode") != "mount_v1":
                continue
            gate = payload.get("gate")
            if not isinstance(gate, dict):
                continue
            history.append(
                {
                    "run_id": row.get("id"),
                    "round_index": int(payload.get("round_index") or 1),
                    "gate": gate,
                    "promotion": payload.get("promotion"),
                    "candidate": payload.get("candidate"),
                    "summary": payload.get("summary"),
                    "changed_paths": [
                        f"{p.get('repo')}:{path}"
                        for p in (payload.get("repo_patches") or [])
                        if isinstance(p, dict)
                        for path in (p.get("changed_paths") or [])
                    ],
                }
            )
            if len(history) >= 5:
                break
        if not history:
            return None
        latest = dict(history[0])
        latest["history"] = history
        return latest

    def _start_claimed(
        self,
        row: dict[str, Any],
        *,
        driver: MountRunDriver,
        outbound_rule_builder: Callable[[dict[str, Any]], dict[str, Any] | None]
        | None,
        prior_evaluation: dict[str, Any] | None,
        now: float,
    ) -> dict[str, Any]:
        payload = dict(row["payload"])
        spec_data = dict(payload["spec"])
        # A no-change round never enters the evaluation queue. Register before
        # launch, outside the failure handler: storage outages leave a recoverable
        # pending claim. Marker creation is idempotent after lost acknowledgements.
        if (
            self._track_draft
            and spec_data.get("bot_experience")
            and rounds.controls(payload)
        ):
            self._track_draft(row)
        try:
            spec_data = receipts.freeze_paired_total(
                spec_data, self._evaluation_profiles
            )
            outbound_rule = (
                outbound_rule_builder(spec_data)
                if outbound_rule_builder is not None
                else None
            )
            spec = _spec_from_payload(
                row["id"], spec_data, outbound_operation_rule=outbound_rule
            )
            if payload.get("recover_start") and payload["phase"] == "snapshot_ready":
                # Mark the handoff before issuing CREATE. A plain store can
                # launch once, but a successor may not replay a lost response.
                payload = payload | {"phase": "pending"}
                row = self._journal.move(row, "running", payload)
            state = driver.start_strategy(
                spec, now=now, prior_evaluation=prior_evaluation
            )
            if state.phase == "pending" and payload.get("recover_start"):
                return row
            if state.phase == "snapshot_pending" and payload["phase"] == state.phase:
                return row
            if state.phase == "snapshot_ready":
                spec_data["repo_pins"] = [
                    name + "=" + item["sha"]
                    for name, item in sorted(state.frozen_repos.items())
                ]
            next_payload = payload | {
                "spec": spec_data,
                "phase": state.phase,
                "mount_state": state.to_dict(),
            }
            if prior_evaluation is not None:
                next_payload["prior_evaluation_run_id"] = prior_evaluation.get("run_id")
            return self._journal.move(row, "running", next_payload)
        except Exception as exc:
            return self._fail_safe(row, payload, f"start_strategy: {exc}")

    def _advance_running(
        self,
        row: dict[str, Any],
        *,
        driver: MountRunDriver,
        store: ObjectStoreBridgeProtocol | None,
        now: float,
    ) -> dict[str, Any]:
        payload = dict(row["payload"])
        spec = _spec_from_payload(row["id"], dict(payload["spec"]))
        mount_state = MountRunState.from_dict(dict(payload["mount_state"]))
        try:
            frozen = receipts.freeze_paired_total(
                payload["spec"], self._evaluation_profiles
            )
            if frozen is not payload["spec"]:
                # The driver reads the journal independently. Persist the upgrade
                # under the existing fence before polling either side again.
                return self._journal.move(row, "running", payload | {"spec": frozen})
            if mount_state.phase == "strategy_running":
                next_state, settlement = driver.poll_strategy(
                    mount_state, spec, now=now
                )
                if next_state.phase == "failed":
                    return self._fail_safe(
                        row,
                        payload | {"mount_state": next_state.to_dict()},
                        next_state.error or "strategy_failed",
                    )
                if settlement is None:
                    return row
                updated = payload | {
                    "tasks_merged": settlement.tasks_merged,
                    "summary": settlement.summary,
                    "candidate": settlement.candidate,
                    "repo_patches": [rp.to_json() for rp in settlement.repo_patches],
                    **(
                        {"report_sha256": settlement.report_sha256}
                        if spec.bot_experience
                        else {"report_md": _read_optional_report_md(store, spec)}
                    ),
                    "phase": next_state.phase,
                    "mount_state": next_state.to_dict(),
                }
                if settlement.next_mode and settlement.next_mode.blocked_reason:
                    updated["blocked_reason"] = settlement.next_mode.blocked_reason
                if next_state.phase == "eval_queued":
                    return self._journal.move(row, "running", updated)
                if (
                    rounds.controls(updated)
                    and next_state.phase == "completed"
                    and (spec.paired_bot_eval or not spec.bot_experience)
                    and not spec.params.get("analysis_only")
                    and not settlement.candidate
                    and not settlement.repo_patches
                    and not updated.get("blocked_reason")
                ):
                    return rounds.finish_no_change(
                        self._journal,
                        row,
                        updated,
                        store=store,
                        disabled=spec.paired_bot_eval
                        and bot_profiles.disabled_at_execution(store, updated["spec"]),
                    )
                if rounds.controls(updated):
                    return rounds.finish_unevaluated(self._journal, row, updated)
                if is_loop(updated):
                    updated["loop_status"] = (
                        "stopped:no_candidate"
                        if not settlement.repo_patches
                        else "stopped:no_evaluation"
                    )
                return self._journal.move(row, "completed", updated)

            if mount_state.phase == "eval_queued":
                if store and payload.get("eval_completion"):
                    # Same trusted marker as the worker, after both environments retired.
                    key_path = spec.run_oss_prefix() + "/eval/output/result.json"
                    if store.read_bytes(key_path) is None:
                        store.write_bytes(
                            key_path, json.dumps(payload["eval_completion"]).encode()
                        )
                patches = _patches_from_payload(payload)
                next_state, eval_settlement = driver.poll_evaluation(
                    mount_state, spec, repo_patches=patches, now=now
                )
                if next_state.phase == "failed":
                    return self._fail_safe(
                        row,
                        payload | {"mount_state": next_state.to_dict()},
                        next_state.error or "evaluation_failed",
                    )
                if eval_settlement is None:
                    if mount_state.request_sha256 is None and next_state.request_sha256:
                        # Persist the verified legacy dispatch pin under the same
                        # journal fence, even when the receiver is still running.
                        return self._journal.move(
                            row,
                            "running",
                            payload | {"mount_state": next_state.to_dict()},
                        )
                    return row
                updated = payload | {
                    "evaluation_kind": eval_settlement.kind,
                    "mount_state": next_state.to_dict(),
                }
                if eval_settlement.feedback:
                    updated["feedback"] = eval_settlement.feedback
                    if eval_settlement.final_cases is not None:
                        updated["final_cases"] = eval_settlement.final_cases
                        updated["comparison"] = eval_settlement.comparison.model_dump(
                            mode="json"
                        )
                if eval_settlement.scores is not None:
                    updated.update(scores=eval_settlement.scores, phase="completed")
                    if is_loop(updated) or rounds.controls(updated):
                        return finish_round(self._journal, row, updated, store=store)
                    return self._journal.move(row, "completed", updated)
                if eval_settlement.baseline is not None:
                    updated["baseline"] = asdict(eval_settlement.baseline)
                if eval_settlement.gate is not None:
                    updated["gate"] = {
                        "verdict": eval_settlement.gate.verdict.value,
                        "reasons": list(eval_settlement.gate.reasons),
                        "paired_confirmation_ids": list(
                            eval_settlement.gate.paired_confirmation_ids
                        ),
                        "used_stage2": eval_settlement.gate.used_stage2,
                    }
                if spec.paired_bot_eval:
                    updated.update(_bot_review(spec, payload, eval_settlement, store))
                    if payload["spec"].get("api"):
                        updated["feedback"] = bot_feedback.archive(
                            store, spec, mount_state, updated
                        )
                        if (
                            is_loop(updated) or rounds.controls(updated)
                        ) and bot_profiles.disabled_at_execution(
                            store, updated["spec"]
                        ):
                            updated.update(
                                phase="completed",
                                recommendation="hold",
                                loop_status="stopped:profile_disabled",
                            )
                            if rounds.controls(updated):
                                updated["consecutive_no_change"] = 0
                            return rounds.complete(self._journal, row, updated)
                        if is_loop(updated):
                            return finish_round(
                                self._journal, row, updated, store=store
                            )
                        if rounds.controls(updated):
                            return rounds.complete(self._journal, row, updated)
                    if updated["phase"] == "await_human_approval":
                        return self._journal.move(row, "completed", updated)
                elif eval_settlement.promotion is not None:
                    updated["promotion"] = {
                        "action": eval_settlement.promotion.action.value,
                        "reasons": list(eval_settlement.promotion.reasons),
                        "auto_merge": eval_settlement.promotion.auto_merge,
                    }
                    if (
                        eval_settlement.promotion.action
                        is PromotionAction.MANUAL_APPROVAL_REQUIRED
                        and not rounds.controls(updated)
                    ):
                        updated["phase"] = "await_human_pr_approval"
                        if is_loop(updated):
                            updated["loop_status"] = "stopped:awaiting_approval"
                        return self._journal.move(row, "completed", updated)

                if is_loop(updated) or rounds.controls(updated):
                    updated["phase"] = "completed"
                    return finish_round(self._journal, row, updated, store=store)

                # When evaluation did not PASS, decide whether to auto-enqueue the next
                # RSI round or stop cleanly at max_rounds / max_no_improve_rounds.
                if (
                    eval_settlement.gate is not None
                    and eval_settlement.gate.verdict.value != "PASS"
                ):
                    spec_data = dict(payload["spec"])
                    max_rounds = int(spec_data.get("max_rounds") or 1)
                    max_no_improve = int(spec_data.get("max_no_improve_rounds") or 2)
                    round_index = int(payload.get("round_index") or 1)
                    no_improve = int(payload.get("consecutive_no_improve") or 0) + 1
                    updated["consecutive_no_improve"] = no_improve
                    if round_index < max_rounds and no_improve < max_no_improve:
                        next_round = round_index + 1
                        loop_key = str(payload.get("loop_key") or row["id"])
                        next_req_key = f"{loop_key}:round-{next_round}"
                        sub_key = key(
                            spec.scope,
                            str(payload.get("operator") or "system"),
                            next_req_key,
                        )
                        next_payload = {
                            "io_mode": "mount_v1",
                            "phase": "pending",
                            "spec": spec_data,
                            "operator": str(payload.get("operator") or "system"),
                            "loop_key": loop_key,
                            "round_index": next_round,
                            "consecutive_no_improve": no_improve,
                            "parent_run_id": row["id"],
                        }
                        total_seconds = max(
                            60, spec.max_wall_clock_s + spec.eval_timeout_s + 300
                        )
                        next_run_id = self._journal.submit(
                            spec.scope,
                            sub_key,
                            key(next_payload),
                            next_payload,
                            total_seconds,
                        )
                        updated["next_round_run_id"] = next_run_id
                        updated["loop_status"] = "continued_next_round"
                    elif no_improve >= max_no_improve:
                        updated["loop_status"] = "stopped:max_no_improve_rounds_reached"
                    else:
                        updated["loop_status"] = "stopped:max_rounds_reached"

                if not spec.paired_bot_eval:
                    updated["phase"] = "completed"
                return self._journal.move(row, "completed", updated)

            return row
        except Exception as exc:
            return self._fail_safe(row, payload, f"advance_running: {exc}")

    def _fail_safe(
        self, row: dict[str, Any], payload: dict[str, Any], error: str
    ) -> dict[str, Any]:
        try:
            return self._journal.move(
                row, "failed", payload | {"phase": "failed", "error": error}
            )
        except RunConflict:
            return row
