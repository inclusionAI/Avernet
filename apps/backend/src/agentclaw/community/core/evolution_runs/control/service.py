"""Scope the control plane before any existence lookup or side effect."""

import asyncio
from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from agentclaw.community.core.bot_genome.errors import RevisionNotFound
from agentclaw.community.core.bot_genome.models import Provenance, ProvenanceKind
from agentclaw.community.core.evolution_runs.experience_exporter import (
    BotExperienceSnapshotSpec,
)
from agentclaw.community.core.evolution_runs.protocols import RunConflict

from . import (
    auto_pr,
    bot_catalog,
    bot_profiles,
    catalog,
    datasets,
    submissions,
    task_config,
    views,
    workbench,
)
from .bot_access import OWNER_OPERATIONS, check_owner_capacity, owner_enabled
from .delivery import deliver
from .experience_dataset import pin_retry
from .objects import Objects, digest, encode, now, page, require, segment, unpack
from .policy import MountedPolicy
from .protocols import Actor, Failure, MountRuntime, Rejected, ReleaseStore
from .releases import Release
from .repositories import independent, resolve_independent
from .review import review

WRITES = (
    workbench.WRITES
    | datasets.WRITES
    | bot_catalog.WRITES
    | bot_profiles.WRITES
    | {
        "upload",
        "archive",
        "publish",
        "version_create",
        "rollback",
        "disable",
        "enable",
        "run_create",
        "retry",
        "clone",
        "cancel",
        "append",
        "eval_cancel",
        "eval_retry",
        "review",
        "apply",
        "create_pr",
    }
)


def brief(record):
    return {k: v for k, v in record.items() if k not in ("files", "inline", "prompt")}


@dataclass
class Context:
    actor: Actor
    environment: str
    cfg: MountedPolicy
    runtime: MountRuntime
    journal: Any
    bots: Any
    promotion: Any = None
    draft_queue: Any = None

    @property
    def registry(self) -> ReleaseStore:
        return self.runtime.registry

    @property
    def objects(self):
        return Objects(self.registry, self.actor)

    @property
    def ownership(self):
        return {
            "owner": self.actor.owner,
            "tenant": self.actor.tenant,
            "environment": self.environment,
        }

    def base(self, ref, protocol):
        release = self.registry.resolve(ref)
        if not release:
            pin = self.runtime.pin(self.cfg.template_pins.get(ref, ""))
            require(pin, "template_unavailable", Failure.UNAVAILABLE)
            release = Release(ref, protocol, pin)
        require(release.protocol == protocol, "incompatible_template", Failure.CONFLICT)
        return release

    def resolve_bot(self, spec):
        return self.bots.resolve(spec)

    def parent(self, bot):
        registry = self.bots.registry.get()
        try:
            return registry.get_revision(bot, "active").revision.id
        except RevisionNotFound:
            frozen = asyncio.run(
                registry.capture(
                    bot, created_by=Provenance(ProvenanceKind.USER, self.actor.owner)
                )
            )
            return frozen.revision.revision.id

    @property
    def bot_only(self):
        return self.actor.owner not in self.cfg.operators

    def owned(self, row):
        api = (((row or {}).get("payload") or {}).get("spec") or {}).get("api") or {}
        if self.bot_only:
            exp = row["payload"]["spec"].get("bot_experience") if api else None
            if not (
                api.get("owner_source") is True
                and exp
                and exp.get("owner_id") == self.actor.owner
                and exp.get("actor_id") == self.actor.owner
                and row["scope"] == self.cfg.scopes.get("bot")
            ):
                return False
        return all(api.get(k) == v for k, v in self.ownership.items())

    def check(self, row):
        require(self.owned(row), "resource_not_found", Failure.MISSING)
        exp = row["payload"]["spec"].get("bot_experience")
        if exp:
            self.resolve_bot(BotExperienceSnapshotSpec(**exp))
            if exp.get("draft_only"):
                from .draft_jobs import import_legacy

                row = import_legacy(self, row)
        return row

    def row(self, rid):
        segment(rid)
        for scope in self.cfg.scopes.values():
            row = self.journal.get(scope, rid)
            if row:
                return self.check(row)
        raise Rejected(Failure.MISSING, "resource_not_found")

    def rows(self):
        result = []
        for scope in self.cfg.scopes.values():
            index = 1
            while True:
                total, rows = self.journal.page(scope, index, 100)
                for row in rows:
                    if self.owned(row):
                        try:
                            result.append(self.check(row))
                        except PermissionError:
                            continue
                if 100 * index >= total or not rows:
                    break
                index += 1
        return sorted(result, key=lambda r: (r["created"], r["id"]), reverse=True)


class DisabledControl:
    """Keep the mounted API closed until a deployment provides its trusted ports."""

    def execute_mounted_request(
        self, actor, operation, ids, query, body, files, key, etag
    ):
        raise Rejected(Failure.MISSING, "resource_not_found")


class Service:
    def __init__(
        self,
        *,
        cfg: MountedPolicy,
        environment,
        tenant,
        runtime: Callable[[], MountRuntime],
        cache,
        journal,
        bots,
        promotion=None,
        draft_queue=None,
    ):
        self.draft_queue = draft_queue
        self.promotion = promotion
        self.cfg, self.environment, self.tenant = cfg, environment, tenant
        self.runtime, self.cache, self.journal, self.bots = (
            runtime,
            cache,
            journal,
            bots,
        )

    @contextmanager
    def write_lock(self, ctx):
        """Serialize owner writes from both HTTP and draft reconciliation."""
        cache = self.cache()
        lock = "rsi:control:" + digest(ctx.objects.root.encode())
        token = cache.acquire_lock_strict(lock, ttl=180)
        require(token, "write_busy", Failure.CONFLICT)
        try:
            yield
        finally:
            cache.release_lock(lock, token)

    def context(self, actor):
        cfg = self.cfg
        require(
            cfg.enabled
            and actor.tenant == self.tenant
            and bool(actor.owner)
            and (actor.owner in cfg.operators or owner_enabled(cfg)),
            "access_denied",
            Failure.DENIED,
        )
        return Context(
            actor,
            self.environment,
            cfg,
            self.runtime(),
            self.journal(),
            self.bots,
            self.promotion,
            self.draft_queue,
        )

    def execute_mounted_request(
        self, actor, operation, ids, query, body, files, key, etag
    ):
        cfg = self.cfg
        if operation in bot_catalog.WRITES | bot_profiles.WRITES or operation in {
            "publish",
            "version_create",
            "rollback",
            "enable",
            "disable",
        }:
            require(actor.owner in cfg.publishers, "access_denied", Failure.DENIED)
        if actor.owner not in cfg.operators:
            require(
                operation in OWNER_OPERATIONS and not files,
                "access_denied",
                Failure.DENIED,
            )
        ctx = self.context(actor)
        for value in ids.values():
            segment(value)
        try:
            if operation not in WRITES:
                return views.public(
                    dispatch(ctx, operation, ids, query, body, files, etag, "", "")
                )
            require(
                isinstance(key, str) and 0 < len(key) <= 160, "idempotency_key_required"
            )
            # A former operator must not replay cached privileged responses.
            scope = ctx.ownership | ({"bot_only": True} if ctx.bot_only else {})
            seed = digest(encode([scope, operation, ids, key]))
            fingerprint = digest(
                encode(
                    [
                        body,
                        etag,
                        {k: [n, digest(data)] for k, (n, data) in files.items()},
                    ]
                )
            )
            with self.write_lock(ctx):
                saved = ctx.objects.read("requests/" + seed, True)
                if saved:
                    if ctx.bot_only and operation not in workbench.WRITES:
                        rid = (
                            ids.get("rid")
                            or ids.get("eid")
                            or saved["response"].get("run_id")
                        )
                        require(rid, "resource_not_found", Failure.MISSING)
                        ctx.row(rid)
                    require(
                        saved["fingerprint"] == fingerprint,
                        "idempotency_conflict",
                        Failure.CONFLICT,
                    )
                    if operation == "apply":
                        run = ctx.row(ids["rid"])["payload"]
                        if (run["spec"].get("bot_experience") or {}).get("draft_only"):
                            latest = run.get("delivery")
                            require(
                                latest
                                and latest.get("attempt")
                                == saved["response"].get("attempt"),
                                "delivery_attempt_changed",
                                Failure.CONFLICT,
                            )
                            return views.public(latest)
                    return saved["response"]
                response = None
                if operation in {
                    "run_create",
                    "retry",
                    "clone",
                    "append",
                    "eval_retry",
                }:
                    rid = ctx.journal.replay(seed, fingerprint)
                    if rid:
                        api = ctx.row(rid)["payload"]["spec"]["api"]
                        response = {
                            "run_id": api.get("parent_run_id", rid),
                            "status": "queued",
                        }
                        if "parent_run_id" in api:
                            response.update(evaluation_id=rid)
                if not response:
                    response = views.public(
                        dispatch(
                            ctx,
                            operation,
                            ids,
                            query,
                            body,
                            files,
                            etag,
                            seed,
                            fingerprint,
                        )
                    )
                ctx.objects.write(
                    "requests/" + seed,
                    {
                        "fingerprint": fingerprint,
                        # Cache only the attempt identity. Delivery status lives in SQL.
                        "response": {"attempt": response["attempt"]}
                        if operation == "apply" and "attempt" in response
                        else response,
                        "operation": operation,
                        "at": now(),
                    },
                    immutable=True,
                )
                return response
        except RunConflict as exc:
            raise Rejected(Failure.CONFLICT, "run_conflict") from exc
        except PermissionError as exc:
            raise Rejected(Failure.DENIED, "access_denied") from exc
        except (KeyError, ValueError, TypeError, IndexError) as exc:
            raise Rejected(Failure.INVALID, "invalid_request") from exc


def dispatch(ctx, op, ids, q, body, files, etag, seed, fingerprint):
    objects = ctx.objects
    require(
        not files
        or op in ("upload", "publish", "version_create", "run_create", "clone"),
        "unexpected_upload",
    )
    if op in bot_profiles.READS | bot_profiles.WRITES:
        return bot_profiles.dispatch(ctx, op, ids, q, body, etag, seed)
    if op in bot_catalog.READS | bot_catalog.WRITES:
        return bot_catalog.dispatch(ctx, op, ids, q, body, etag, seed)
    if op in datasets.READS | datasets.WRITES:
        return datasets.dispatch(ctx, op, ids, q, body, seed)
    if op == "upload":
        require(set(body) == {"name"} and set(files) == {"file"})
        return brief(
            objects.snapshot("in_" + seed[:32], body["name"], unpack(files["file"]))
        )
    if op in ("inputs", "strategies"):
        items = [
            brief(r)
            for r in objects.list(op)
            if not r.get("inline")
            and q.get("name", "") in r["name"]
            and ("status" not in q or r.get("status") == q["status"])
            and q.get("since", "") <= r["created_at"] <= q.get("until", "9999")
        ]
        return page(sorted(items, key=lambda x: x["created_at"], reverse=True), q)
    if "input_id" in ids:
        key = "inputs/" + ids["input_id"]
        entry = objects.read(key)
        require(not entry["inline"], "resource_not_found", Failure.MISSING)
        if op == "archive":
            return brief(
                objects.write(key, entry | {"status": "archived", "archived_at": now()})
            )
        return brief(entry) | {
            "manifest": page(
                [
                    e
                    for e in entry["files"]
                    if e["path"].startswith(q.get("prefix", ""))
                ],
                q,
            )
        }
    if op in ("publish", "version_create"):
        return catalog.publish(ctx, ids.get("sid"), body, files, etag)
    if "sid" in ids:
        return strategy(ctx, op, ids, body, q, etag)
    if op == "profiles":
        from .snapshots import baseline

        return page(
            [
                dict(
                    profile_ref=k,
                    baseline=None
                    if v.get("mode") == "candidate_only"
                    else baseline(ctx, v),
                    **({"mode": "paired"} | v),
                )
                for k, v in ctx.cfg.profiles.items()
            ],
            q,
        )
    if op == "evaluators":
        return page(
            [
                {
                    "evaluator_ref": k,
                    "profiles": [
                        name
                        for name, p in ctx.cfg.profiles.items()
                        if p["evaluator_ref"] == k
                    ],
                }
                for k in dict.fromkeys(
                    p["evaluator_ref"] for p in ctx.cfg.profiles.values()
                )
            ],
            q,
        )
    if ctx.bot_only and op in ("run_create", "clone", "retry"):
        check_owner_capacity(ctx)
    if op in workbench.READS | workbench.WRITES:
        return workbench.dispatch(ctx, op, ids, q, body, etag, seed)
    if op == "task_template":
        return task_config.template(ctx, ids["kind"])
    if op == "task_preview":
        return task_config.preview(ctx, body)
    if op == "run_create":
        if "config_version" in body:
            require(not files, "unexpected_upload")
            task = task_config.normalize(ctx, body)
            return submissions.submit(
                ctx,
                files=files,
                seed=seed,
                fingerprint=fingerprint,
                standard_config=body,
                **task,
            )
        return submissions.submit(ctx, body, files, seed, fingerprint)
    if op == "runs":
        return views.run_page(ctx, q)
    row = ctx.row(ids.get("rid") or ids.get("eid"))
    p = row["payload"]
    spec = p["spec"]
    api = spec["api"]
    require(
        "rid" not in ids or not api.get("parent_run_id"),
        "resource_not_found",
        Failure.MISSING,
    )
    if "eid" in ids:
        require(
            api["request"].get("evaluation")
            and (api.get("parent_run_id") or submissions.candidate_id(row)),
            "resource_not_found",
            Failure.MISSING,
        )
    if op == "append":
        return submissions.append(ctx, row, body, seed, fingerprint)
    if op == "eval_retry":
        require(
            row["state"] in ("expired", "failed"), "not_retryable", Failure.CONFLICT
        )
        source = ctx.row(api.get("parent_run_id", row["id"]))
        return submissions.append(
            ctx,
            source,
            api.get("bot_policy", {}).get("evaluation", {})
            | bot_profiles.replay_evaluation(ctx, spec)
            | {"candidate_id": submissions.candidate_id(source)},
            seed,
            fingerprint,
        )
    if op == "retry":
        require(
            row["state"] in ("expired", "failed", "cancelled"),
            "not_retryable",
            Failure.CONFLICT,
        )
        bindings = api["inputs"]
        if spec.get("bot_experience") and isinstance(bindings, dict):
            # Older Bot runs stored genome refs here. Only an input-free
            # request can be retried without the original binding records.
            require(
                not api["request"].get("inputs"),
                "input_snapshot_unavailable",
                Failure.CONFLICT,
            )
            bindings = []
        for entry in bindings:
            require(
                objects.read("inputs/" + entry["input_id"])["status"] == "ready",
                "input_archived",
                Failure.CONFLICT,
            )
        if api["release_id"]:
            catalog.resolve(ctx, spec["strategy_ref"], api["release_id"])
        target = api["request"].get("target", {})
        if independent(target):
            source, rules = resolve_independent(ctx.cfg.target_sources, target)
            require(
                source == api.get("snapshot_request")
                and rules == spec["repo_allowlist"],
                "target_changed",
            )
        frozen = deepcopy(spec)
        frozen["api"]["inputs"] = deepcopy(bindings)
        # A retry replays only the failed round, with the same frozen inputs.
        frozen["max_rounds"] = 1
        frozen["api"].pop("create_pr_after_approval", None)
        frozen["api"].pop("task_config", None)
        if "loop_policy" in frozen["api"]:
            frozen["api"]["loop_policy"]["budget"]["max_rounds"] = 1
        frozen["api"]["origin"] = row["id"]
        if "bot_policy" in frozen["api"]:
            bot_policy = frozen["api"]["bot_policy"]
            if "budget" in bot_policy:
                bot_policy["budget"]["max_rounds"] = 1
            bot_policy["delivery"]["auto_apply_best_to_draft"] = False
            frozen["api"]["request"].pop("delivery", None)
        if api.get("experience_version"):
            pin_retry(ctx, row, frozen)
        return submissions.enqueue(ctx, frozen, seed, fingerprint)
    if op == "clone":
        require(
            "inputs" in body
            or not any("part" in i for i in api["request"].get("inputs", [])),
            "resubmit_inline_parts",
        )
        original = {k: v for k, v in api["request"].items() if k != "delivery"}
        thresholds = {
            k: v
            for k, v in api["request"].get("delivery", {}).items()
            if k in {"min_passed_gain", "min_judge_gain", "max_regressions"}
        }
        if thresholds:
            original["delivery"] = thresholds
        if api.get("owner_source") and api.get("inherit_candidate"):
            # A successor carries server-generated feedback, not a user input.
            original = {k: v for k, v in original.items() if k != "feedback"}
        if "evaluation" in original and "evaluation" not in body:
            original = original | {
                "evaluation": bot_profiles.replay_evaluation(ctx, spec)
            }
        if (
            "bot_policy" in api
            and "evaluation" in original
            and "evaluation" not in body
        ):
            original["evaluation"] = (
                api["bot_policy"]["evaluation"] | original["evaluation"]
            )
        return submissions.submit(
            ctx, original | body, files, seed, fingerprint, origin=row["id"]
        )
    if op in ("cancel", "eval_cancel"):
        require(
            row["state"] in ("running", "queued"), "already_terminal", Failure.CONFLICT
        )
        if row["state"] == "queued":
            ctx.journal.move(row, "cancelled", p | {"phase": "cancelled"})
        else:
            ctx.registry.create(
                "rsi/runs/" + row["id"] + "/cancel.json", b'{"cancelled":true}'
            )
        return {
            "id": row["id"],
            "status": "cancelled" if row["state"] == "queued" else "cancelling",
        }
    if op == "review":
        if auto_pr.requested(row) and body.get("decision") == "approve":
            require(
                body.get("evaluation_id") == row["id"],
                "approval_not_ready",
                Failure.CONFLICT,
            )
            saved = review(ctx, row, body, before_save=auto_pr.track)
            try:
                job = auto_pr.enqueue(ctx, ctx.row(row["id"]))
            except OSError:
                # Approval is durable and the pending index was written first.
                job = {"status": "pending"}
            return saved | {"delivery": job}
        return review(ctx, row, body)
    if op == "create_pr":
        require(
            "targets" not in (api.get("snapshot_request") or {}), "target_strategy_only"
        )
    if op in ("create_pr", "apply"):
        return deliver(ctx, row, op, seed)
    return views.query_run(ctx, op, ids, q, row)


def strategy(ctx, op, ids, body, q, etag):
    objects = ctx.objects
    key = "strategies/" + ids["sid"]
    record = objects.read(key)
    if op == "strategy":
        return record
    if op in ("enable", "disable"):
        require(
            isinstance(body.get("reason"), str) and body["reason"].strip(),
            "reason_required",
        )
        return objects.write(
            key,
            record
            | {
                "enabled": op == "enable",
                "reason": body["reason"],
                "updated_at": now(),
            },
        )
    if op == "versions":
        return page([v | {"version": k} for k, v in record["versions"].items()], q)
    if op == "metrics":
        return views.metrics(ctx, record["name"], q)
    if op == "release":
        entry = objects.read("releases/" + ids["release_id"])
        require(
            entry["strategy_id"] == ids["sid"], "resource_not_found", Failure.MISSING
        )
        h = record["versions"][entry["version"]]
        return entry | {
            "status": "active" if h["active"] == ids["release_id"] else "superseded",
            "etag": h["etag"],
        }
    version = ids.get("version", body.get("version"))
    h = record["versions"].get(version)
    require(h, "resource_not_found", Failure.MISSING)
    if op == "rollback":
        require(etag == h["etag"], "release_conflict", Failure.STALE)
        require(
            body["release_id"] in h["releases"], "release_conflict", Failure.CONFLICT
        )
        return catalog.activate(
            ctx, record, objects.read("releases/" + body["release_id"]), h
        )
    return h | {"current": objects.read("releases/" + h["active"])}
