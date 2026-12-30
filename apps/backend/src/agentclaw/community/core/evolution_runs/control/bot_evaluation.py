"""Mounted Bot evaluation, independent of deployment, release storage and device APIs."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from abc import ABC, abstractmethod
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from difflib import unified_diff
from pathlib import Path

from avernet_genome.gene_paths import covers
from avernet_genome.patch_models import GenomePatch

from agentclaw.community.core.bot_genome.canonical import canonicalize, sha256_digest
from agentclaw.community.core.bot_genome.errors import PatchRejected, RevisionNotFound
from agentclaw.community.core.bot_genome.models import (
    BotRef,
    Provenance,
    ProvenanceKind,
    RevisionStatus,
    RunScope,
)

from ..baas_eval_env_runtime import BaasEvalEnvRuntime, EvalEnvProvisionerProtocol
from ..eval_runtime_protocol import EvalCase, EvalTargetRequest
from ..experience_exporter import (
    BotExperienceSnapshotSpec,
    DefaultBotExperienceExporter,
    genome_text_files,
)
from ..protocols import RunConflict
from ..recovery import ArmCheckpoint, EvalCheckpoint, RunLease
from .bot_catalog import verified_cases
from .bot_feedback import save_genome
from .bot_judge import ConversationJudge
from .bot_workspace import LEGACY_TARGET, EvalParentMismatch, asset_paths
from .publication import repeated_candidate


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _original_candidate(journal, row, registry, bot, patch):
    """Resolve an explicit evaluation to the original run's immutable candidate."""
    from .submissions import candidate_id

    payload = row["payload"]
    spec = payload["spec"]
    api = spec["api"]
    origin = api["parent_run_id"]
    source = journal.get(row["scope"], origin)
    if (
        not source
        or source["id"] != origin
        or source["state"] not in ("completed", "failed", "expired")
        or api["mode"] != "evaluation"
        or api["candidate_id"] != candidate_id(source)
    ):
        raise EvalParentMismatch("candidate source changed")
    previous = source["payload"]
    frozen = previous["spec"]
    if (
        previous["candidate"] != payload["candidate"]
        or frozen["api"].get("parent_run_id")
        or any(
            frozen[k] != spec[k] for k in ("strategy_ref", "operator", "bot_experience")
        )
        or any(
            frozen["api"].get(k) != api.get(k)
            for k in ("owner", "tenant", "environment", "release_id")
        )
    ):
        raise EvalParentMismatch("candidate binding changed")
    revision = previous.get("candidate_revision")
    if previous.get("repeated_candidate") and frozen["bot_experience"].get(
        "publication"
    ):
        # Re-run the ordinary registration checks for the current proposal.
        return None
    if revision is None:
        # A strategy-only source has no registered candidate yet.
        return None
    child = registry.get_revision(bot, revision).revision
    if (
        child.id != revision
        or child.parent != patch.base
        or previous.get("parent_revision") != patch.base
        or child.status != RevisionStatus.CANDIDATE
        or child.created_by.kind != ProvenanceKind.STRATEGY_RUN
        or child.created_by.run_id != origin
        or child.created_by.actor != spec["strategy_ref"]
        or child.patch_digest != sha256_digest(canonicalize(patch.to_json()))
        or not any(
            ref.name.startswith(f"candidate/{origin}/") and ref.revision == revision
            for ref in registry.list_refs(bot)
        )
    ):
        raise EvalParentMismatch("registered candidate changed")
    return revision


def _soul(registry, bot, revision_id):
    spec = registry.get_revision(bot, revision_id).spec
    (entry,) = (file for file in spec.persona if file.type == "SOUL.md")
    data = registry.read_content(bot, entry.digest)
    if _digest(data) != entry.digest:
        raise EvalParentMismatch("invalid Genome blob")
    return data


def check_edits(patch, manifest, snapshot):
    rules = tuple(snapshot.allowed_genes) or (LEGACY_TARGET,)
    if patch.base != manifest["id"] or (
        snapshot.allowed_genes and patch.base != snapshot.revision_ref
    ):
        raise ValueError("wrong Genome base")
    if not 1 <= len(patch.ops) <= (32 if snapshot.allowed_genes else 1):
        raise ValueError("invalid asset count")
    seen = set()
    pin = getattr(snapshot, "publication", None)
    for op in patch.ops:
        if (
            op.op != "file.edit"
            or (pin and "documents" in pin and op.target not in pin["documents"])
            or op.target in seen
            or not any(covers(rule, op.target) for rule in rules)
            or (snapshot.allowed_genes and op.target not in manifest["text_files"])
            or (not snapshot.allowed_genes and op.target != LEGACY_TARGET)
        ):
            raise ValueError("candidate outside frozen Bot scope")
        seen.add(op.target)
    return rules


def _assets(registry, bot, revision_id):
    spec = registry.get_revision(bot, revision_id).spec
    return genome_text_files(spec, lambda digest: registry.read_content(bot, digest))


def _asset_diff(old, new):
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
        for gene in sorted(old)
        for line in unified_diff(
            old[gene].decode().splitlines(keepends=True),
            new[gene].decode().splitlines(keepends=True),
            fromfile=f"a/{gene}",
            tofile=f"b/{gene}",
            n=0,
        )
    ).encode()


class BotEvalBinding(ABC):
    """One revision and its case-local transcripts, backed by a deployment provisioner."""

    tag: str
    version_id: int
    binding_id: int
    device_id: str

    def __init__(self, bot: BotRef, registry):
        self.bot = bot
        self.registry = registry
        self.judge: ConversationJudge | None = None
        self.grades = {}
        self.evaluation_options = {}
        self.recovery: ArmCheckpoint | None = None
        self.transcripts: dict[str, list[dict[str, str]]] = {}

    @abstractmethod
    async def exchange(
        self, *, sandbox_id: str, session_id: str | None, prompt: str, seed: int
    ) -> tuple[str, str]:
        """Send a turn through this binding and return its session ID and answer."""

    async def send_message(self, *, bot_id, sandbox_id, session_id, prompt, seed):
        if bot_id != self.bot.bot_id or (
            session_id is not None and session_id not in self.transcripts
        ):
            raise ValueError("unknown evaluation session")
        args = dict(
            sandbox_id=sandbox_id, session_id=session_id, prompt=prompt, seed=seed
        )
        if self.recovery:
            sid, answer = await self.recovery.exchange(self, **args)
        else:
            sid, answer = await self.exchange(**args)
        if not sid or not isinstance(answer, str) or not answer.strip():
            raise ValueError("missing evaluation session or answer")
        if session_id is None:
            if sid in self.transcripts:
                raise ValueError("missing or reused evaluation session")
            self.transcripts[sid] = []
        elif sid != session_id:
            raise ValueError("evaluation session changed during conversation")
        self.transcripts[sid].extend(
            (
                {"role": "user", "content": prompt},
                {"role": "assistant", "content": answer},
            )
        )
        return {"session_id": sid}

    async def list_messages(self, *, session_id):
        return list(self.transcripts[session_id])

    async def score(self, case, transcript):
        if self.judge:
            grade = await self.judge.grade(
                case,
                transcript,
                options=self.evaluation_options,
                recovery=self.recovery if self.evaluation_options else None,
            )
            self.grades[case.case_id] = grade
            if "score" not in grade:
                raise ValueError("unscored conversation")
            return grade["score"] >= self.judge.rule["pass_score"], grade["score"] / 10
        ok = all(
            word.casefold() in transcript[-1]["content"].casefold()
            for word in case.expected_keywords
        )
        return ok, float(ok)

    def runtime(self, on_outcome=None) -> BaasEvalEnvRuntime:
        if not isinstance(self, EvalEnvProvisionerProtocol):
            raise TypeError("the binding must provide an evaluation environment")
        return BaasEvalEnvRuntime(
            provisioner=self,
            spec_loader=self,
            session_api=self,
            scorer=self,
            # The host reserves both leases for the entire evaluation.
            renew_every_n_cases=None,
            on_outcome=on_outcome,
            recovery=self.recovery,
        )

    def evidence(self, results, cases):
        return {
            "tag": self.tag,
            "version_id": self.version_id,
            "binding_id": self.binding_id,
            "device_sha256": _digest(self.device_id.encode()),
            "revision": results[0].revision_id,
            "cases": [
                {
                    "case_id": r.case_id,
                    **(
                        {"grade": self.grades[r.case_id]}
                        if r.case_id in self.grades
                        else {}
                    ),
                    "turn_count": len(r.transcript) // 2,
                    "session_sha256": _digest(r.session_id.encode())
                    if r.session_id
                    else None,
                    "passed": None if r.error else r.passed,
                    "matches": [
                        word.casefold() in r.transcript[-1]["content"].casefold()
                        for word in case.expected_keywords
                    ]
                    if not r.error
                    else [],
                }
                for r, case in zip(results, cases, strict=True)
            ],
        }

    def load_revision(self, revision_id):
        return self.registry.get_revision(self.bot, revision_id).spec, self

    def read(self, digest):
        return self.registry.read_content(self.bot, digest)


@dataclass(frozen=True)
class BotEvalPair:
    parent: BotEvalBinding
    candidate: BotEvalBinding
    publish_id: int
    version: int
    message_timeout_s: int


class _PairProgress:
    """Publish only paired outcomes. Never persist transcripts or an early final result."""

    def __init__(self, request, store, root, parent, child):
        self.request = request
        self.store = store
        self.path = f"{root}/eval/bot-progress.json"
        self.bindings = {"parent": parent, "candidate": child}
        self.outcomes = {"parent": [], "candidate": []}
        self.written = 0
        self.lock = asyncio.Lock()

    async def __call__(self, outcome):
        async with self.lock:
            role = (
                "parent"
                if outcome.revision_id == self.request.parent_revision_id
                else "candidate"
            )
            self.outcomes[role].append(outcome)
            count = min(map(len, self.outcomes.values()))
            if count <= self.written or count == len(self.request.cases):
                return
            arms = {}
            for name, binding in self.bindings.items():
                rows = binding.evidence(
                    self.outcomes[name][:count], self.request.cases[:count]
                )["cases"]
                arms[name] = {
                    "cases": [
                        {
                            k: v
                            for k, v in row.items()
                            if k in ("case_id", "passed", "grade")
                        }
                        for row in rows
                    ]
                }
            data = json.dumps(
                {"conditions_sha256": self.request.conditions_sha256, "arms": arms}
            ).encode()
            await asyncio.to_thread(self.store.write_bytes, self.path, data)
            self.written = count


class MountedBotEvaluation(ABC):
    """Own snapshot selection, candidate commit, paired rollout, journal and verified evidence."""

    def __init__(
        self,
        *,
        registry,
        chats,
        feedback,
        evaluator_ref: str,
        ttl_minutes: int,
        max_duration_s: int,
        complete=None,
    ):
        self.registry, self.chats, self.feedback = registry, chats, feedback
        self.evaluator_ref = evaluator_ref
        self.ttl_minutes = ttl_minutes
        self.max_duration_s = max_duration_s
        self.complete = complete
        self.tasks: dict[str, asyncio.Task] = {}
        self._active_leases: dict[str, RunLease] = {}

    @abstractmethod
    def resolve(self, spec: BotExperienceSnapshotSpec) -> BotRef:
        """Authorize this actor and resolve an unambiguous target Bot."""

    @abstractmethod
    def validate_target(self, gene: str) -> None:
        """Reject any member this deployment cannot materialize safely."""

    @abstractmethod
    def open_pair(
        self,
        bot: BotRef,
        snapshot: BotExperienceSnapshotSpec,
        old: dict[str, bytes],
        new: dict[str, bytes],
    ) -> AbstractAsyncContextManager[BotEvalPair]:
        """Stage disposable bindings, verify the release on exit and reclaim all resources."""

    def include_document(self, gene: str, rules: tuple[str, ...]) -> bool:
        """The generic snapshot exposes text for context. Layouts may restrict visible documents."""
        return True

    def _feedback(self, spec):
        if self.feedback is None or spec.actor_id != spec.owner_id:
            raise PermissionError(
                "feedback requires the Bot owner and a feedback provider"
            )
        rows = self.feedback.get().recent_for_user(
            bot_id=spec.bot_id,
            entity_id=spec.entity_id,
            user_id=spec.owner_id,
            days=spec.days,
            limit=spec.limit,
        )
        return [
            {
                "id": str(row.id),
                "feedback_type": row.feedback_type,
                "reason": row.reason,
                "comment": row.comment,
                "user_message_content": row.user_message_content,
                "message_content": row.message_content,
                "updated_at": row.updated_at.isoformat(),
            }
            for row in rows
        ]

    def export_to_input_dir(self, spec, input_dir: Path):
        bot = self.resolve(spec)
        registry = self.registry.get()
        try:
            parent = registry.get_revision(bot, spec.revision_ref)
        except RevisionNotFound:
            if spec.revision_ref != "active":
                raise
            # A first capture records a draft only; it never moves active.
            parent = asyncio.run(
                registry.capture(
                    bot, created_by=Provenance(ProvenanceKind.USER, spec.actor_id)
                )
            ).revision
        frozen = replace(
            spec,
            owner_id=bot.owner_id,
            entity_type=bot.entity_type,
            revision_ref=parent.revision.id,
            persona_only="" if spec.allowed_genes else LEGACY_TARGET,
        )
        if frozen.draft_only and (frozen.include_sessions or frozen.include_feedback):
            if frozen.actor_id != bot.owner_id or (
                (frozen.include_feedback and self.feedback is None)
                or (frozen.include_sessions and self.chats is None)
            ):
                raise PermissionError("Bot history unavailable")
        counts = DefaultBotExperienceExporter(
            chat_repo=self.chats.get() if spec.include_sessions else None,
            # Old queued runs lacked an explicit feedback choice. Never opt them in on upgrade.
            feedback_loader=self._feedback
            if spec.draft_only and spec.include_feedback
            else None,
            genome_registry=registry,
            include_document=lambda gene: (
                (not frozen.publication or gene in frozen.publication["documents"])
                and self.include_document(gene, frozen.allowed_genes)
            ),
        ).export_to_input_dir(frozen, input_dir)
        if spec.allowed_genes and not counts["genome_files"]:
            raise ValueError("target Genome has no editable text assets")
        if (
            not spec.allowed_genes
            and not (input_dir / "parent_genome/files" / LEGACY_TARGET).is_file()
        ):
            raise ValueError("target Genome has no readable SOUL.md")
        (input_dir / "parent_genome/owner.json").write_text(
            json.dumps({"owner": bot.owner_id})
        )
        return counts

    async def launch(self, row, journal, store):
        payload = row["payload"]
        rid = row["id"]
        if (
            row["state"] != "running"
            or payload.get("phase") != "eval_queued"
            or rid in self.tasks
        ):
            return
        # Never reissue a legacy worker's untracked calls during a rolling upgrade.
        if payload.get("bot_eval_started") and not payload.get("eval_recovery_v1"):
            return
        if payload.get("eval_completion"):
            return  # The poller publishes the sealed completion after a lost acknowledgement.
        # Freeze a wall-clock limit on the first claim. Reattaching must never
        # start a fresh timeout or outlive a shorter caller-specified deadline.
        until = min(
            payload["mount_state"]["eval_deadline_ts"] - 10,
            payload.get("eval_execution_until", time.time() + self.max_duration_s),
        )
        lease = await RunLease.claim(
            journal,
            row,
            "evaluation",
            bot_eval_started=True,
            eval_recovery_v1=True,
            eval_execution_until=until,
        )
        if lease is None:
            return
        task = asyncio.create_task(
            self._execute(lease, journal, store), name=f"rsi-eval-{rid}"
        )
        self.tasks[rid] = task
        self._active_leases[rid] = lease

        def finished(_):
            self.tasks.pop(rid, None)
            self._active_leases.pop(rid, None)

        task.add_done_callback(finished)

    async def shutdown(self):
        tasks = list(self.tasks.values())
        # Only dispatcher shutdown should preserve a live environment. A task
        # unwinding an asyncio timeout also observes cancelling() > 0.
        for lease in self._active_leases.values():
            lease.stopping = True
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _execute(self, lease, journal, store):
        row = lease.row
        try:
            remaining = row["payload"]["eval_execution_until"] - time.time()
            if remaining <= 0:
                raise TimeoutError("evaluation deadline reached")
            async with lease.heartbeat(), asyncio.timeout(remaining):
                await self.evaluate(row, journal, store, lease=lease)
        except asyncio.CancelledError:
            # A worker shutdown is not a user cancellation. SQL cancellation wins the CAS.
            await lease.relinquish()
            raise
        except RunConflict:
            return
        except Exception as exc:
            if lease.row["payload"].get("eval_completion"):
                return  # The next poll repairs a lost completion marker.
            try:
                await lease.update(
                    state="failed",
                    release=True,
                    phase="failed",
                    error=f"bot_eval:{type(exc).__name__}",
                )
            except RunConflict:
                pass

    async def evaluate(self, row, journal, store, *, lease=None):
        rid, p = row["id"], row["payload"]
        spec = p["spec"]
        cases = verified_cases(spec)
        plan = spec.get("bot_plan")
        judge = None
        if plan and plan["rule"]["kind"] == "llm_judge":
            judge = ConversationJudge(plan["rule"], self.complete)
        if spec["evaluator_ref"] != self.evaluator_ref:
            raise ValueError("unexpected evaluation conditions")
        root = f"rsi/runs/{rid}"

        async def read(key):
            return await asyncio.to_thread(store.read_bytes, f"{root}/{key}")

        manifest = json.loads(await read("input/parent_genome/manifest.json"))
        owner = json.loads(await read("input/parent_genome/owner.json"))["owner"]
        snapshot = replace(
            BotExperienceSnapshotSpec(**spec["bot_experience"]), owner_id=owner
        )
        bot = await asyncio.to_thread(self.resolve, snapshot)
        raw = await read("output/candidate/genome_patch.json")
        if _digest(raw) != p["candidate"]["patch_sha256"]:
            raise ValueError("Genome patch changed after settlement")
        patch = GenomePatch.model_validate_json(raw)
        rules = check_edits(patch, manifest, snapshot)
        for op in patch.ops:
            self.validate_target(op.target)
        if spec["operator"] != snapshot.actor_id:
            raise PermissionError("invalid evaluation operator")
        registry = self.registry.get()
        origin = (spec.get("api") or {}).get("parent_run_id")
        candidate_id = p.get("candidate_revision")
        if candidate_id:
            if p["parent_revision"] != patch.base:
                raise EvalParentMismatch("restored candidate parent changed")
        elif origin:
            candidate_id = await asyncio.to_thread(
                _original_candidate, journal, row, registry, bot, patch
            )
        if candidate_id is None:
            # A first evaluation can register a strategy-only output. Anchor
            # it to its producer so another evaluation can retry the same patch.
            origin = origin or rid
            try:
                record = await registry.commit_patch(
                    bot,
                    patch,
                    created_by=Provenance(
                        ProvenanceKind.STRATEGY_RUN,
                        spec["strategy_ref"],
                        run_id=origin,
                        principal=snapshot.actor_id,
                    ),
                    status=RevisionStatus.CANDIDATE,
                    run=RunScope(origin, spec["strategy_ref"], rules),
                )
                candidate_id = record.revision.revision.id
            except PatchRejected as exc:
                if not snapshot.publication or [r.code for r in exc.reasons] != [
                    "already_recorded"
                ]:
                    raise
                candidate_id = await asyncio.to_thread(
                    repeated_candidate, registry, bot, patch, snapshot.publication
                )
                p = p | {"repeated_candidate": True}
        p = p | {"parent_revision": patch.base, "candidate_revision": candidate_id}
        checkpoint = None
        if lease:
            await lease.update(
                **{
                    k: p[k]
                    for k in (
                        "parent_revision",
                        "candidate_revision",
                        "repeated_candidate",
                    )
                    if k in p
                }
            )
            row = lease.row
            checkpoint = EvalCheckpoint(lease, store)
        else:
            row = await asyncio.to_thread(journal.move, row, "running", p)
        request = EvalTargetRequest(
            run_id=rid,
            bot_id=bot.bot_id,
            owner_id=owner,
            actor_id=snapshot.actor_id,
            bot_version=patch.base,
            bot_type=bot.bot_type,
            engine_type=bot.engine_type,
            parent_revision_id=patch.base,
            candidate_revision_id=candidate_id,
            cases=tuple(
                EvalCase(
                    str(r.get("case_id", i)),
                    tuple(r["turns"]) if "turns" in r else (r["prompt"],),
                    tuple(r["keywords"]),
                    metadata={"reference": r.get("reference", [])},
                )
                for i, r in enumerate(cases)
            ),
            conditions_sha256=spec["conditions_sha256"],
            ttl_minutes=self.ttl_minutes,
        )
        if snapshot.allowed_genes:
            old = await asyncio.to_thread(_assets, registry, bot, patch.base)
            new = await asyncio.to_thread(_assets, registry, bot, candidate_id)
            if (
                manifest["text_files"]
                != {k: hashlib.sha256(v).hexdigest() for k, v in old.items()}
                or old.keys() != new.keys()
                or {k for k in old if old[k] != new[k]}
                != {op.target for op in patch.ops}
            ):
                raise EvalParentMismatch("Genome changed outside frozen files")
            # Verify the released bytes and the remote binding for each patch member.
            old = {op.target: old[op.target] for op in patch.ops}
            new = {k: new[k] for k in old}
        else:
            old = {
                LEGACY_TARGET: await asyncio.to_thread(_soul, registry, bot, patch.base)
            }
            new = {
                LEGACY_TARGET: await asyncio.to_thread(
                    _soul, registry, bot, candidate_id
                )
            }
            if old[LEGACY_TARGET] != await read(
                f"input/parent_genome/files/{LEGACY_TARGET}"
            ):
                raise EvalParentMismatch("frozen parent file changed")

        def check_revisions():
            child = registry.get_revision(bot, candidate_id).revision
            if (
                child.parent != patch.base
                or child.status != RevisionStatus.CANDIDATE
                or self.resolve(snapshot) != bot
            ):
                raise EvalParentMismatch("Bot or candidate changed")

        await asyncio.to_thread(check_revisions)
        async with self.open_pair(bot, snapshot, old, new) as bindings:
            pin = snapshot.publication
            if pin and (bindings.publish_id, bindings.version) != (
                pin["publish_id"],
                pin["version"],
            ):
                raise EvalParentMismatch("publication changed since submission")
            parent, child = bindings.parent, bindings.candidate
            parent.judge = child.judge = judge
            options = (
                (spec.get("api") or {}).get("bot_policy", {}).get("evaluation", {})
            )
            parent.evaluation_options = child.evaluation_options = options
            if checkpoint:
                parent.recovery = ArmCheckpoint(checkpoint, "p", parent)
                child.recovery = ArmCheckpoint(checkpoint, "c", child)
            progress = (
                _PairProgress(request, store, root, parent, child) if plan else None
            )
            report, before, after = await parent.runtime(
                progress
            ).evaluate_isolated_pair(request, child.runtime(progress))
            await asyncio.to_thread(check_revisions)

        diff_path = (
            "evaluation/genome.diff"
            if snapshot.allowed_genes
            else "evaluation/SOUL.md.diff"
        )
        diff = _asset_diff(old, new)
        pair = {
            "diff_file": f"{root}/eval/output/{diff_path}",
            "publish_id": bindings.publish_id,
            "version": bindings.version,
            "message_timeout_s": options.get(
                "case_timeout_s", bindings.message_timeout_s
            ),
            "parent": parent.evidence(before, request.cases),
            "candidate": child.evidence(after, request.cases),
            "patch_file": f"{root}/output/candidate/genome_patch.json",
        }
        genome = await asyncio.to_thread(save_genome, store, root, p, new)
        p = p | genome
        from .bot_evidence import store_conversations

        pair["conversation_sha256"] = await store_conversations(
            store, rid, request.cases, before, after
        )
        pair_bytes = json.dumps(pair, sort_keys=True).encode()
        pair_path = "evaluation/pair.json"
        data = report.model_dump_json().encode()
        path = "evaluation/comparison.json"
        result = {
            "io_mode": "mount_v1",
            "stage": "evaluate",
            "run_id": rid,
            "attempt": 1,
            "ref": self.evaluator_ref,
            "status": "completed",
            "evaluation_kind": "comparison",
            "report_file": path,
            "files": {
                path: _digest(data),
                pair_path: _digest(pair_bytes),
                diff_path: _digest(diff),
            },
        }
        for name, body in ((path, data), (pair_path, pair_bytes), (diff_path, diff)):
            await asyncio.to_thread(
                store.write_bytes, f"{root}/eval/output/{name}", body
            )
            if await read(f"eval/output/{name}") != body:
                raise ValueError("evaluation evidence readback mismatch")
        # A crash between the SQL commit and completion marker needs no new environment.
        evidence = dict(
            bot_eval_pair=pair,
            comparison=report.model_dump(mode="json"),
            evidence=result["files"],
        )
        if lease:
            await lease.update(
                **evidence, **genome, eval_completion=result, release=True
            )
        else:
            await asyncio.to_thread(journal.move, row, "running", p | evidence)
        await asyncio.to_thread(
            store.write_bytes,
            f"{root}/eval/output/result.json",
            json.dumps(result).encode(),
        )


class OpenClawBotEvaluation(MountedBotEvaluation):
    """Share the exact OpenClaw document policy between export and candidate admission."""

    def validate_target(self, gene: str) -> None:
        asset_paths(gene)

    def include_document(self, gene: str, rules: tuple[str, ...]) -> bool:
        if not any(covers(rule, gene) for rule in rules):
            return False
        try:
            self.validate_target(gene)
        except EvalParentMismatch:
            return False
        return True
