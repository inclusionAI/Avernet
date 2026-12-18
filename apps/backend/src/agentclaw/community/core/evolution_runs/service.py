"""Candidate-only, explicitly admitted smoke profiles. No plugin imports or sandbox clients."""

import asyncio
import json
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import uuid4

from agentclaw.community.core.bot_genome.genome_registry_protocol import (
    GenomeRegistryProtocol,
)
from agentclaw.community.core.bot_genome.models import (
    BotRef,
    Provenance,
    ProvenanceKind,
    RevisionStatus,
    RunScope,
)
from agentclaw.community.core.bot_genome.promotion.promotion_service_protocol import (
    GenomePromotionServiceProtocol,
    ManualPromotionAuthorization,
)
from agentclaw.community.core.content_store.tree import decode_tree_bytes
from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionBindingRepositoryProtocol,
    EvolutionReleaseRepositoryProtocol,
)
from avernet_evolution.evaluation_wire import EvaluationInput, validated_score
from avernet_evolution.smoke_profiles import (
    CASES,
    MEETING,
    SKILL,
    SOUL,
    parent_evidence,
)
from avernet_genome.gene_paths import persona_path
from avernet_genome.mutation_scope import (
    FrozenMutationScope,
    mutation_problems,
    resolve_scope,
)
from avernet_genome.patch_models import GenomePatch
from injector import ProviderOf, inject

from .protocols import EvolutionRunServiceProtocol, RunConflict, RunJournal, key


class OfflineRuns(EvolutionRunServiceProtocol):
    @inject
    def __init__(
        self,
        journal: RunJournal,
        bindings: EvolutionBindingRepositoryProtocol,
        releases: EvolutionReleaseRepositoryProtocol,
        registry: GenomeRegistryProtocol,
        promotions: ProviderOf[GenomePromotionServiceProtocol],
    ):
        self.promotions = promotions
        self.journal, self.bindings, self.releases, self.registry = (
            journal,
            bindings,
            releases,
            registry,
        )

    def journal_port(self) -> RunJournal:
        return self.journal

    def submit(
        self,
        env,
        tenant,
        bot,
        operator,
        request_key,
        body,
        profiles,
        *,
        delegation=None,
        delegated_space=None,
    ):
        scope = key(env, tenant, bot.entity_id, bot.bot_id)
        submission, fingerprint = key(scope, operator, request_key), key(body)
        prior = self.journal.replay(submission, fingerprint)
        if prior:
            return prior
        draft = self.bindings.get(env, tenant, bot.entity_id, bot.bot_id) or {}
        binding = next(
            (b for b in draft.get("bindings", []) if b["id"] == body["binding_id"]),
            None,
        )
        if binding and delegation and delegation.matches(binding):
            if (
                type(delegated_space) is not int or delegated_space <= 0
                or bot.engine_type != delegation.engine
                or operator != bot.owner_id
                or body.get("params")
                or body.get("budget") is not None
            ):
                raise ValueError("delegation unavailable")
            native_pins = delegation.pins(binding, self.releases, env, tenant)
            if delegation.normalize_pins(draft["pins"].get(binding["id"], {})) != native_pins:
                raise ValueError("delegated release changed")
            parent = self.registry.get_revision(bot, "active")
            payload = dict(
                **native_pins,
                executor="delegated",
                binding_id=binding["id"],
                binding_etag=draft["etag"],
                profile=delegation.profile,
                parent=parent.revision.id,
                scope=None,
                bot=asdict(bot),
                operator=operator,
                budget=binding["budget"],
                space=str(delegated_space),
                params=binding["params"],
                scores=None,
                events=[],
                stage="strategy",
                bot_env=env,
                delegated_lane=key(env, tenant, operator),
            )
            return self.journal.submit(
                scope,
                submission,
                fingerprint,
                payload,
                binding["budget"]["max_wall_clock_s"],
            )
        if (
            not binding
            or body.get("budget") is not None
            or body.get("params")
            or binding["params"]
            or binding["auto_promote_ceiling"] is not None
            or binding["verification_profile"] not in profiles
        ):
            raise ValueError("unsupported smoke binding")
        pins = draft["pins"][binding["id"]]
        profile = binding["verification_profile"]
        strategy_image, evaluator_image, model = profiles[profile]
        if not evaluator_image:
            raise ValueError("missing evaluator")
        meeting = profile == MEETING
        target = SKILL if meeting else SOUL
        if (pins["strategy"]["image"], pins["evaluator"]["image"]) != (
            strategy_image,
            evaluator_image,
        ):
            raise ValueError("plugin pair not approved")
        strategy = self.releases.lookup(
            env, tenant, "strategy", *binding["strategy"].rsplit("@", 1)
        )
        evaluator = self.releases.lookup(
            env, tenant, "evaluator", *binding["evaluator"].rsplit("@", 1)
        )
        if (
            not strategy
            or strategy["needs"]
            != (
                {"candidates@1": {}, "models@1": {}}
                if meeting
                else {"candidates@1": {}}
            )
            or not strategy.get("mutation_capability")
            or not evaluator
            or evaluator["gene"] != ("skills" if meeting else "persona")
        ):
            raise ValueError("unsupported plugin contract")
        from avernet_evolution.core.evolution_strategy.params_schema import validate

        if validate({}, strategy.get("params_schema") or {}):
            raise ValueError("smoke profile requires a parameterless strategy")
        budget = binding["budget"]
        if budget["max_wall_clock_s"] > 1800 or (
            budget["max_rollouts"] is not None
            and budget["max_rollouts"] < (2 * len(CASES) if meeting else 2)
        ):
            raise ValueError("invalid smoke budget")
        if meeting and (budget["max_usd"] <= 0 or budget["max_tokens"] is not None):
            raise ValueError(
                "model profile requires a positive spend ceiling and no separate token budget"
            )
        parent = self.registry.get_revision(bot, "active")
        frozen = resolve_scope(
            parent.spec,
            parent.policy,
            strategy["mutation_capability"],
            binding["mutation_scope"],
            tuple(binding["allowed_genes"]),
            platform_mutable=(target,),
        )
        if frozen.targets != (target,):
            raise ValueError("not an authorized existing target")
        payload = dict(
            **pins,
            binding_id=binding["id"],
            binding_etag=draft["etag"],
            profile=profile,
            model=model,
            budget=budget,
            parent=parent.revision.id,
            scope=frozen.model_dump(mode="json"),
            bot=asdict(bot),
            operator=operator,
            scores={},
            stage="parent",
            events=[],
            case_id=CASES[0] if meeting else "persona-heading",
            seed=1,
        )
        return self.journal.submit(
            scope, submission, fingerprint, payload, budget["max_wall_clock_s"]
        )

    async def review(self, row, bot, operator, body, profiles):
        p = row["payload"]
        candidate = p.get("candidate", {})
        if (
            row["state"] != "completed"
            or bot.owner_id != operator
            or p["bot"] != asdict(bot)
            or candidate.get("revision") != body.revision
            or p["parent"] != body.expected_parent
            or p.get("verdict") not in {"improved", "not_improved"}
        ):
            raise RunConflict
        approve = body.decision == "approve"
        if approve and (
            p["verdict"] != "improved"
            or profiles.get(p["profile"])
            != (p["strategy"]["image"], p["evaluator"]["image"], p["model"])
        ):
            raise RunConflict
        intent = body.model_dump() | {"user_id": operator}
        review = await asyncio.to_thread(
            self.journal.record_review,
            row,
            intent
            | {
                "at": datetime.now(UTC).isoformat(),
                **({"authorization_id": uuid4().hex} if approve else {}),
            },
        )
        if any(review[k] != v for k, v in intent.items()):
            raise RunConflict
        if not approve:
            return {"review": review, "promotion": None}
        # Reuse the persisted capability after response loss. Only Genome may claim delivery.
        auth = ManualPromotionAuthorization(
            id=review["authorization_id"],
            authorized_at=review["at"],
            user_id=operator,
            reason=review["reason"],
            revision_id=body.revision,
            parent_revision_id=p["parent"],
            candidate_id=candidate["candidate_id"],
            run_id=row["id"],
            strategy=p["strategy"]["ref"],
        )
        receipt = await self.promotions.get().promote_manual(bot, auth)
        return {
            "review": review,
            "promotion": {
                "id": receipt.id,
                "status": receipt.status.value,
                "apply_id": receipt.apply_id,
            },
        }

    def assignment(self, row):
        p = row["payload"]
        stage = p["stage"]
        bot = BotRef(**p["bot"])
        if p.get("executor"):
            from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant

            release = self.releases.lookup(
                p["bot_env"], get_current_avernet_tenant(), "strategy",
                *p["strategy"]["ref"].rsplit("@", 1),
            )
            if not release or release["runtime"]["image"] != p["strategy"]["image"]:
                raise ValueError("delegated release changed")
            job = {
                k: p[k]
                for k in ("profile", "stage", "space", "operator", "bot_env")
            }
            job.update(
                run_id=row["id"],
                params=p["params"] if "params" in p else {"goal": p["goal"]},
                ref=p["strategy"]["ref"],
                bot={k: p["bot"][k] for k in ("owner_id", "bot_id")},
                deadline=row["deadline"],
            )
            return dict(
                run=row["id"],
                attempt=row["fence"],
                deadline=row["deadline"],
                image=p["strategy"]["image"],
                job=job,
            )
        revision = p["candidate"]["revision"] if stage == "candidate" else p["parent"]
        rev = self.registry.get_revision(bot, revision)
        meeting = p["profile"] == MEETING
        if meeting:
            entry = next(
                s
                for s in rev.spec.skills
                if s.origin == "local" and s.name == "meeting-actions-local"
            )
            blob = self.registry.read_content(bot, entry.digest)
            if len(blob) > 128 * 1024:
                raise ValueError("oversized meeting package")
            text = dict(decode_tree_bytes(blob) or ())["SKILL.md"]
        else:
            digest = next(
                f.digest for f in rev.spec.persona if persona_path(f.type) == SOUL
            )
            text = self.registry.read_content(bot, digest)
        if len(text) > 16 * 1024:
            raise ValueError("projection too large")
        plugin = p["strategy" if stage == "strategy" else "evaluator"]
        job = dict(
            stage=stage,
            ref=plugin["ref"],
            revision=revision,
            text=text.decode(),
            run_id=row["id"],
        )
        if meeting:
            job["profile"] = MEETING
        if stage != "strategy":
            job["evaluation"] = self.evaluation(row).model_dump(mode="json")
        return dict(
            run=row["id"],
            attempt=row["fence"],
            deadline=row["deadline"],
            image=plugin["image"],
            job=job,
            **(
                {"model": p["model"], "max_usd": p["budget"]["max_usd"]}
                if meeting
                else {}
            ),
        )

    @staticmethod
    def evaluation(row):
        p = row["payload"]
        return EvaluationInput(
            assignment_id=key("evaluation", row["fence"])[:32],
            evaluator=p["evaluator"]["ref"],
            bot=BotRef(**p["bot"]),
            revision_id=p["parent"]
            if p["stage"] == "parent"
            else p["candidate"]["revision"],
            case_id=p["case_id"],
            seed=p["seed"],
        )

    async def finish(self, row, result, sandbox):
        p = dict(row["payload"])
        stage = p["stage"]
        bot = BotRef(**p["bot"])
        meeting = p["profile"] == MEETING
        idx = len(p["events"]) + 1
        event = dict(
            id=idx,
            at=datetime.now(UTC).isoformat(),
            kind="sandbox_completed",
            authority="arca-sandbox",
            sandbox_id=sandbox,
            details=dict(
                stage=stage,
                cleanup="destroyed",
                job_id=f"{row['id']}_{stage}",
                image=p["strategy" if stage == "strategy" else "evaluator"][
                    "image"
                ].rsplit("@", 1)[1],
            ),
        )
        if meeting and stage != "strategy":
            event["details"]["job_id"] += "_" + p["case_id"].split("/")[-1]
        p["events"] = [*p["events"], event]
        if p.get("executor"):
            tid = row.get("expected_task_id")
            if not tid or p.get("native_task") or result != {"kind": "delegated", "task_id": tid}:
                raise ValueError("invalid delegated receipt")
            p["native_task"] = {"task_id": tid, "status": "accepted", "version": 0}
            return await asyncio.to_thread(self.journal.move, row, "running", p)
        if stage == "strategy":
            if set(result) != {"patch"}:
                raise ValueError("invalid strategy result")
            if result["patch"] is None:
                return await asyncio.to_thread(
                    self.journal.move, row, "completed", p | {"reason": "no_candidate"}
                )
            patch = GenomePatch.model_validate(result["patch"])
            frozen = FrozenMutationScope.model_validate(p["scope"])
            if (
                patch.evidence != list(parent_evidence(row["id"], p["profile"]))
                or patch.base != p["parent"]
                or not patch.ops
                or mutation_problems(
                    patch,
                    frozen,
                    (
                        await asyncio.to_thread(
                            self.registry.get_revision, bot, p["parent"]
                        )
                    ).spec,
                )
            ):
                raise ValueError("candidate outside frozen parent or scope")
            # Fence before the external registry write. A crashed commit is not re-dispatched.
            row = await asyncio.to_thread(self.journal.move, row, "committing", p)
            run = RunScope(
                row["id"], p["strategy"]["ref"], frozen.targets, mutation_scope=frozen
            )
            try:
                record = await self.registry.commit_patch(
                    bot,
                    patch,
                    created_by=Provenance(
                        ProvenanceKind.STRATEGY_RUN,
                        run.strategy,
                        run_id=run.run_id,
                        principal=p["operator"],
                    ),
                    status=RevisionStatus.CANDIDATE,
                    run=run,
                )
            except Exception:
                await asyncio.to_thread(
                    self.journal.move,
                    row,
                    "failed",
                    p | {"reason": "candidate_commit_unconfirmed"},
                )
                raise
            revision = record.revision.revision
            p["candidate"] = dict(
                candidate_id=revision.patch_digest, revision=revision.id, verdict=None
            )
            return await asyncio.to_thread(
                self.journal.move,
                row,
                "queued",
                p
                | {
                    "stage": "candidate",
                    "case_id": CASES[0] if meeting else p["case_id"],
                },
            )
        score = validated_score(
            self.evaluation(row), json.dumps(result, allow_nan=False).encode()
        )
        event["details"].update(
            score=score,
            case_id=p["case_id"],
            seed=p["seed"],
            evidence_ref=f"eval:{event['details']['job_id']}",
        )
        if meeting:
            if score not in (0, 1):
                raise ValueError("IFEval strict scores must be binary")
            scores = [
                e["details"]["score"]
                for e in p["events"]
                if e["details"]["stage"] == stage
            ]
            if len(scores) < len(CASES):
                return await asyncio.to_thread(
                    self.journal.move,
                    row,
                    "queued",
                    p | {"case_id": CASES[len(scores)]},
                )
            score = sum(scores) / len(CASES)
        p["scores"] = {**p["scores"], stage: score}
        if stage == "parent":
            return await asyncio.to_thread(
                self.journal.move, row, "queued", p | {"stage": "strategy"}
            )
        verdict = "improved" if score > p["scores"]["parent"] else "not_improved"
        return await asyncio.to_thread(
            self.journal.move,
            row,
            "completed",
            p
            | {"verdict": verdict, "candidate": p["candidate"] | {"verdict": verdict}},
        )
