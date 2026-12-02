"""Hosted product runtime capabilities; public defaults remain fail-closed.

These adapters are composition-root seams over installed infrastructure:

* Bot identity and current ownership come from the scoped Bot repository.
* Progress verification accepts authenticated users without an owner check; Bot
  library callers retain their allocated executor/owner checks.
* The stage-improvement decision is an actual Bot call that must return a typed
  JSON proposal; no worker prose is silently promoted into a privileged action.
* Notifications use the deployment's configured notification sender.

The adapters do not fabricate runtime facts when the required ports are absent.
"""

from __future__ import annotations


import asyncio
import json
from hashlib import sha256

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.product_runtime import (
    OwnerProductRuntimeAuthorization,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    AgentRef,
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum as A,
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_contracts import (
    AdjustmentProposal,
    CandidateScore,
    StrategyDescriptor,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_policy import (
    AdaptiveUntilAccepted,
    ParallelBestOf,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    Adjustment,
    ExecutionIdentity,
    RolloutIdentityPort,
    SessionRoute,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)

from agentclaw.community.log import get_logger
from .runtime_logging import runtime_logged, runtime_span
from .multi_rollout_state import validate_proposal
from .feedback_shutdown import is_explicit_shutdown_request, require_shutdown_request
from .replanning_conversation import (
    ReplanningConversationRepository,
    wait_for_replanning_run,
)
from .plan_bot_constants import PLAN_SELECTION_REF
from .stage_replanning import (
    parse_replanning_result,
    render_replanning_request,
)


logger = get_logger()


class BotRepositoryRolloutIdentity(RolloutIdentityPort):
    """Resolve a unique live Bot and its current owner in the current scope."""

    def __init__(self, bots: BotRepository) -> None:
        self._bots = bots

    def resolve(self, candidate: AgentRef, context: ActorContext) -> ExecutionIdentity:
        del context
        if candidate.agent_type != "bot" or not candidate.agent_id.strip():
            raise Invalid("OpenAPI execution requires a configured Bot candidate")
        raw_bot_id, _, explicit_owner = candidate.agent_id.partition(":")
        if not raw_bot_id.strip():
            raise Invalid("configured Bot candidate has no Bot identity")
        owner = explicit_owner if explicit_owner.strip() else ""
        if owner:
            matches = self._bots.list_matches_by_current_owner(raw_bot_id, owner)
            if len(matches) != 1:
                raise Invalid("configured Bot candidate has no unique live owner match")
        else:
            state, repository_owner = self._bots.classify_forum_recipient(raw_bot_id)
            if state != "live":
                raise Invalid(f"configured Bot candidate is {state}")
            owner = repository_owner or ""
        if not owner.strip():
            raise Invalid("configured Bot candidate has no current owner")
        return ExecutionIdentity(raw_bot_id, owner, "online")


class BotProductRuntimeAuthorization(OwnerProductRuntimeAuthorization):
    """Validate candidate identities without a caller/Collet ownership restriction."""

    def __init__(self, identity: BotRepositoryRolloutIdentity) -> None:
        self._identity = identity

    def check_candidate(self, candidate, context, snapshot) -> None:
        self._identity.resolve(candidate, context)


class OpenApiProgressEvidence:
    """Authorize user reports or allocated Bot facts; acceptance content is trusted."""

    def require(self, acceptance_ref: str) -> None:
        if acceptance_ref != "trusted-evidence/v1":
            raise Invalid("unsupported trusted evidence capability")

    async def verify(
        self,
        acceptance_ref,
        route: SessionRoute,
        conditions,
        artifacts,
        acceptances,
        context: ActorContext,
    ) -> None:
        self.require(acceptance_ref)
        if route.provider != "openapi_bot":
            raise Invalid("unsupported evidence route provider")
        is_user = context.actor.principal_type == "human"
        is_executor = context.actor == PrincipalRef(
            "bot", route.bot_id
        ) and context.accountable_principal_ref == PrincipalRef("human", route.owner_id)
        if context.source != "product_progress" or not (is_user or is_executor):
            raise Forbidden(
                "acceptance evidence requires an authenticated user or allocated Bot"
            )
        # Acceptance content is trusted caller input: the authenticated user or
        # allocated Bot decides coverage and evidence, so acceptances are
        # not cross-checked against the frozen stage conditions here (they may be
        # empty, partial, duplicated, or carry no artifacts).


class AdaptiveStageImprovementStrategy:
    """Hosted strategy adapter for adaptive iteration and plan-Bot fan-out.

    Adaptive profiles call the configured replanning Bot, never the Stage
    executor. Plan-Bot profiles use deterministic ordinal selection over
    candidates that already passed frozen trusted acceptance.
    """

    _REFERENCE = "stage-improvement-agent@1"
    _RUBRIC = "human-feedback-stage-improvement@1"
    _BOT_CONFIG = "to_do_task_re_plan_bot"

    def __init__(
        self,
        bot: OpenApiBotDeliveryPort,
        identities: BotRepositoryRolloutIdentity,
        configs: TaskConfigRepositoryProtocol,
        env: str,
        conversations: ReplanningConversationRepository,
    ) -> None:
        self._bot = bot
        self._identities = identities
        self._configs = configs
        self._env = env
        self._conversations = conversations

    def require(self, policy, stages, context) -> StrategyDescriptor:
        del context
        if type(policy.strategy) is ParallelBestOf:
            if policy.strategy.selection_ref != PLAN_SELECTION_REF:
                raise Invalid("parallel selection capability is not installed")
            if any(
                candidate.agent_type != "bot"
                for stage in stages
                for candidate in stage.candidates
            ):
                raise Invalid("plan fan-out only installs Bot execution candidates")
            return StrategyDescriptor(
                reference=PLAN_SELECTION_REF,
                rubric="plan-bot/first-accepted@1",
                evaluator_ref="trusted-evidence/v1",
                minimum=0,
                maximum=1,
            )
        if (
            type(policy.strategy) is not AdaptiveUntilAccepted
            or policy.strategy.adaptation_ref != self._REFERENCE
            or policy.strategy.feedback_mode != "interactive"
        ):
            raise Invalid("interactive stage improvement is not installed")
        if any(
            candidate.agent_type != "bot"
            for stage in stages
            for candidate in stage.candidates
        ):
            raise Invalid("stage improvement only installs Bot execution candidates")
        return StrategyDescriptor(
            reference=self._REFERENCE,
            rubric=self._RUBRIC,
            evaluator_ref="trusted-evidence/v1",
            minimum=0,
            maximum=1,
        )

    async def evaluate(self, descriptor, snapshot, qualified, context):
        del snapshot, context
        if (
            type(descriptor) is not StrategyDescriptor
            or descriptor.reference != PLAN_SELECTION_REF
        ):
            raise Invalid("adaptive strategy does not select parallel candidates")
        # Every qualified candidate already passed frozen trusted acceptance.
        # The controller breaks equal scores by candidate ordinal, so the
        # earliest qualified plan wins deterministically without a new Agent.
        return tuple(
            CandidateScore(rollout_id, 1, "passed frozen trusted acceptance")
            for rollout_id in qualified
        )

    @runtime_logged
    async def propose_adjustment(
        self, reference, snapshot, feedback, context
    ) -> AdjustmentProposal:
        if reference != self._REFERENCE:
            raise Invalid("stage improvement capability reference changed")
        identity = await asyncio.to_thread(self._planning_identity, context)
        prompt = render_replanning_request(snapshot, feedback)
        logger.info(
            "CONTEXT_COLLAB， multi_rollout.improvement.dispatch collet_id=%d rollout_id=%d status=%s",
            snapshot.collet.id,
            snapshot.current_rollout_id,
            snapshot.current().status.value,
        )
        # Keep the loaded rollout in bootstrap idempotency, not the skill message.
        request_digest = sha256(
            json.dumps(
                {
                    "message": prompt,
                    "actor": context.actor.to_dict(),
                    "rollout_id": snapshot.current_rollout_id,
                },
                sort_keys=True,
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        conversation = await asyncio.to_thread(
            self._conversations.reserve,
            snapshot.collet.id,
            identity,
            request_digest,
            context,
        )
        metadata = {
            "product_collet_id": snapshot.collet.id,
            "product_rollout_id": snapshot.current_rollout_id,
            "product_capability": self._REFERENCE,
            "lifecycle_stage": identity.lifecycle_stage,
        }
        send_options = {}
        if conversation.session_id is not None:
            metadata["session_id"] = conversation.session_id
            # The bound conversation already has the task context. Follow-ups
            # contain only the user's original text, even after reconstruction.
            prompt = feedback
        else:
            send_options["message_id"] = conversation.first_message_id
        with runtime_span(
            "replanning.bot.call",
            snapshot=snapshot,
            bot_id=identity.bot_id,
            metadata=metadata,
        ):
            sent = await self._bot.send_message(
                bot_id=f"{identity.bot_id}:{identity.owner_id}",
                message=prompt,
                metadata=metadata,
                **send_options,
            )
            if type(sent.session_id) is not str or not sent.session_id.strip():
                raise Invalid("replanning Bot returned no real session")
            if (
                conversation.session_id is not None
                and sent.session_id != conversation.session_id
            ):
                raise Invalid("replanning Bot changed the Collet conversation session")
            if type(sent.run_id) is not str or not sent.run_id.strip():
                raise Invalid("replanning Bot returned no real run")
            await asyncio.to_thread(
                self._conversations.bind, conversation, sent.session_id
            )
            run = await wait_for_replanning_run(self._bot, sent.run_id)
        # The provider result is untrusted. Log its shape/status before parsing,
        # then only validated action enums/counts, never its prose or credentials.
        status = run["status"].upper()
        log = logger.info if status == "COMPLETED" else logger.error
        prefix = (
            "CONTEXT_COLLAB， " if status == "COMPLETED" else "CONTEXT_COLLAB_ERROR, "
        )
        log(
            "%sreplanning.bot.result collet_id=%d rollout_id=%d run_id=%r status=%s result_type=%s",
            prefix,
            snapshot.collet.id,
            snapshot.current_rollout_id,
            sent.run_id,
            status,
            type(run.get("result")).__name__,
        )
        proposal = parse_replanning_result(run, snapshot, feedback=feedback)
        result_summary = {
            "action": proposal.type.value,
            "patch_count": len(proposal.patches),
            "rerun_count": len(proposal.rerun),
            "stage_actions": [
                {"stage_index": index, "action": stage.type.value}
                for index, stage in enumerate(proposal.stage_adjustments)
            ],
        }
        logger.info(
            "CONTEXT_COLLAB， multi_rollout.improvement.parsed collet_id=%d rollout_id=%d run_id=%r result=%s",
            snapshot.collet.id,
            snapshot.current_rollout_id,
            sent.run_id,
            json.dumps(result_summary, sort_keys=True),
        )
        return proposal

    def _planning_identity(self, context: ActorContext) -> ExecutionIdentity:
        row = self._configs.get_by_name(env=self._env, config_name=self._BOT_CONFIG)
        if row is None or row.config_type != "single_string":
            raise Invalid("to_do_task_re_plan_bot requires a single_string task_config")
        try:
            name = json.loads(row.config_value)
        except (TypeError, ValueError):
            raise Invalid("to_do_task_re_plan_bot must contain a JSON string") from None
        if type(name) is not str or not name.strip():
            raise Invalid("to_do_task_re_plan_bot must name a replanning Bot")
        return self._identities.resolve(AgentRef("bot", name.strip()), context)


class OpenApiCandidateIsolation:
    """Provide a one-candidate OpenAPI session namespace for the frozen graph."""

    def __init__(self, identities: BotRepositoryRolloutIdentity) -> None:
        self._identities = identities

    def require(self, reference, execution_ref, stages, context) -> int:
        del context
        if reference != "per-candidate-workspace@1":
            raise Invalid("unsupported candidate isolation capability")
        if execution_ref != "openapi-bot/v1":
            raise Invalid("candidate isolation does not support this executor")
        if any(
            candidate.agent_type != "bot"
            for stage in stages
            for candidate in stage.candidates
        ):
            raise Invalid("OpenAPI isolation requires Bot candidates")
        return 1

    async def prepare(self, reference, namespace, candidate, context) -> dict[str, str]:
        self.require(reference, "openapi-bot/v1", (), context)
        identity = self._identities.resolve(candidate, context)
        material = (
            f"{namespace}:{identity.bot_id}:{identity.owner_id}:{identity.lifecycle_stage}"
        ).encode()
        return {
            "workspace": f"openapi-run:{namespace}",
            "artifact_namespace": f"artifacts:{sha256(material).hexdigest()}",
            "execution_key": f"execution:{sha256(material).hexdigest()}",
        }

    async def verify_route(
        self, reference, namespace, route: SessionRoute, context
    ) -> None:
        del namespace, context
        if reference != "per-candidate-workspace@1":
            raise Invalid("unsupported candidate isolation capability")
        if (
            route.provider != "openapi_bot"
            or not route.session_id.strip()
            or not route.run_id.strip()
            or not route.bot_id.strip()
            or not route.owner_id.strip()
        ):
            raise Invalid("OpenAPI route does not carry an isolated real session")

    async def verify_artifacts(self, reference, namespace, artifacts, context) -> None:
        self.require(reference, "openapi-bot/v1", (), context)
        del namespace
        if not artifacts:
            raise Invalid("isolated acceptance requires artifact evidence")


class ChannelFeedbackNotifications:
    """Delivery through the configured notification channel; no local no-op."""

    def __init__(self, sender) -> None:
        self._sender = sender

    def require(self) -> None:
        if not getattr(self._sender, "channels", frozenset()):
            raise Invalid("feedback notification sender is not installed")

    @runtime_logged
    async def notify(self, key, collet_id, rollout_id, deadline, context) -> None:
        del key
        from agentclaw.community.plugin_api.notify_sender import NotifyMessage

        message_id = self._sender.send(
            NotifyMessage(
                title="Product rollout等待人工反馈",
                body=(
                    f"Collet {collet_id} rollout {rollout_id} 已失败。"
                    f"请在 {deadline} 前提交处理反馈。"
                ),
                recipient=context.actor.principal_id,
                extra={
                    "product_collet_id": collet_id,
                    "product_rollout_id": rollout_id,
                    "feedback_deadline": deadline,
                },
            ),
            channel=next(iter(self._sender.channels)),
        )
        if not message_id:
            raise Invalid("feedback notification delivery failed")


class FeedbackShutdownInteraction:
    """Recognize only an explicit authenticated shutdown request outside waiting."""

    @runtime_logged
    async def propose(self, snapshot, content, context):
        del snapshot, context
        if is_explicit_shutdown_request(content):
            return Adjustment(
                A.SHUTDOWN,
                "我已经收到你的互动反馈，针对当前任务，作出如下决策:\n"
                "结论：停止任务。\n"
                "方案：不再推进后续执行；正在运行的任务将请求取消。\n"
                "原因：你已明确要求停止任务。",
            )
        return Adjustment(
            A.DO_NOTHING,
            "Only an explicit shutdown request is accepted outside feedback waiting.",
        )


class AdaptiveProductFeedbackInteraction:
    """Adapt the governed stage-improvement Bot to the five-table interaction port."""

    def __init__(self, strategy) -> None:
        self._strategy = strategy

    @runtime_logged
    async def propose(self, snapshot, content, context):
        if snapshot.stopped:
            raise Conflict("rollout has been stopped")
        if snapshot.multi is not None and isinstance(
            snapshot.multi.policy.strategy, ParallelBestOf
        ):
            # A plan batch only accepts explicit human stop; producing another
            # candidate or editing a plan would be a different strategy.
            return await FeedbackShutdownInteraction().propose(
                snapshot, content, context
            )
        failed = tuple(
            stage.name
            for stage in snapshot.current().stages
            if stage.status in {S.ACCEPTANCE_FAILED, S.RUN_FAILED}
        )
        shutdown = await FeedbackShutdownInteraction().propose(
            snapshot, content, context
        )
        if shutdown.type is A.SHUTDOWN:
            return shutdown
        proposal = await self._strategy.propose_adjustment(
            self._strategy._REFERENCE, snapshot, content, context
        )
        validate_proposal(snapshot, proposal)
        require_shutdown_request(
            proposal.type, proposal.stage_adjustments, feedback=content
        )
        known = {stage.name for stage in snapshot.specs}
        if proposal.type is A.SHUTDOWN or proposal.type is A.DO_NOTHING:
            if proposal.rerun or proposal.patches:
                raise Invalid("this adjustment cannot edit stages")
            return Adjustment(
                proposal.type,
                proposal.message,
                stage_adjustments=proposal.stage_adjustments,
            )
        if proposal.type not in {A.RE_DO, A.OPTIMIZE}:
            raise Invalid("unsupported adjustment action")
        stages = tuple(proposal.rerun)
        instruction = ""
        if proposal.type is A.OPTIMIZE:
            stages = (
                tuple(
                    dict.fromkeys(
                        (*proposal.rerun, *(patch.stage for patch in proposal.patches))
                    )
                )
                or failed
            )
            instruction = (
                proposal.message
                + "\n"
                + "\n".join(
                    f"Stage {patch.stage}：\n{patch.instruction}"
                    for patch in proposal.patches
                    if patch.instruction
                )
            )
        if not stages:
            stages = failed
        if not stages or any(
            type(name) is not str or name not in known for name in stages
        ):
            raise Invalid("adjustment names no known stage")
        return Adjustment(
            proposal.type,
            proposal.message,
            stages,
            instruction,
            proposal.stage_adjustments,
        )
