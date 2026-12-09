"""Business-neutral, live candidate-scope enforcement for DSL effects."""

import asyncio
from collections.abc import Mapping

from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CandidateScopeBinding,
    CollaborationCandidateScopeHook,
    CollaborationHost,
)
from ..errors import ContextCollabValidationError as Invalid
from .actor_context import ActorContext
from ..l2_agent_network.network_refs import PrincipalRef

NEW_WORK = {"plan", "select", "recruit", "group", "dispatch"}
READ_OR_CLEANUP = {"cancel", "reconcile", "messages", "verify"}
PUBLIC_BINDING = CandidateScopeBinding("public", "")


def snapshot_binding(snapshot: dict) -> CandidateScopeBinding:
    value = snapshot.get("candidate_scope_binding")
    if (
        value is None
        and "candidate_scope_binding" not in snapshot
        and "platform_auto" not in snapshot
    ):
        return PUBLIC_BINDING  # Pre-hook ordinary DSL executions keep public discovery.
    if type(value) is not dict or set(value) != {"hook", "reference"}:
        raise Invalid("missing/invalid candidate scope binding")
    try:
        return CandidateScopeBinding(**value)
    except ValueError as exc:
        raise Invalid("invalid candidate scope binding") from exc


def scope_owner(owner: dict) -> ActorContext:
    return ActorContext(PrincipalRef.from_dict(owner), "collaboration_candidate_scope")


class CandidateScopePolicy:
    def __init__(self, hooks: Mapping[str, CollaborationCandidateScopeHook]):
        self.hooks = dict(hooks)
        if "public" in self.hooks:
            raise Invalid("public candidate scope is reserved")

    def resolve(
        self, binding: CandidateScopeBinding, owner: ActorContext
    ) -> CandidateScope:
        if type(binding) is not CandidateScopeBinding:
            raise Invalid("candidate scope binding is required")
        if binding == PUBLIC_BINDING:
            return CandidateScope("public")
        hook = self.hooks.get(binding.hook)
        if hook is None:
            raise Invalid("candidate scope hook is not installed")
        scope = hook.resolve(
            binding.reference,
            initiator_type=owner.actor.principal_type,
            initiator_id=owner.actor.principal_id,
        )
        if type(scope) is not CandidateScope:
            raise Invalid("candidate scope hook returned an invalid scope")
        return scope

    def host(self, host, snapshot, owner):
        return CandidateScopedCollaborationHost(
            host, self, snapshot_binding(snapshot), scope_owner(owner)
        )


class CandidateScopedCollaborationHost:
    """Resolve outside locks, constrain Host IO, and independently validate replies."""

    def __init__(self, host: CollaborationHost, policy, binding, owner):
        self.host, self.policy, self.binding, self.owner = host, policy, binding, owner
        self.scope = None

    def refresh(self):
        self.scope = self.policy.resolve(self.binding, self.owner)
        if self.scope.kind == "allowlist" and not self.scope.bot_ids:
            raise Invalid("candidate scope contains no eligible Bots")
        return self.scope

    def check_selection(self, payload: dict, *, refresh=True):
        scope = self.refresh() if refresh or self.scope is None else self.scope
        roster = []
        for field in ("participants", "candidates"):
            value = payload.get(field, [])
            if (
                type(value) is not list
                or len(value) > 100
                or any(
                    type(v) is not str or not v.strip() or len(v) > 256 for v in value
                )
            ):
                raise Invalid("collaboration selection requires Bot identifiers")
            roster.extend(value)
        if "bot" in payload:
            if type(payload["bot"]) is not str or not payload["bot"].strip():
                raise Invalid("collaboration dispatch requires a Bot identifier")
            roster.append(payload["bot"])
        if scope.kind == "allowlist" and not set(roster) <= set(scope.bot_ids):
            raise Invalid("collaboration Bot is outside the candidate scope")

    def require(self, capabilities, skills, roster, context):
        scope = None
        if set(capabilities) - READ_OR_CLEANUP:
            scope = self.refresh()
            self.check_selection({"participants": roster}, refresh=False)
        return self.host.require(
            capabilities, skills, roster, context, candidate_scope=scope
        )

    async def execute(self, kind, operation_id, payload, context):
        if kind in NEW_WORK:
            # Normally populated by preflight require; no business IO under SQL locks.
            await asyncio.to_thread(
                self.check_selection, payload, refresh=self.scope is None
            )
            payload = {**payload, "candidate_scope": self.scope.to_dict()}
        result = await self.host.execute(kind, operation_id, payload, context)
        if kind in {"plan", "select", "recruit", "group"} and type(result) is dict:
            await asyncio.to_thread(self.check_selection, result, refresh=False)
            await asyncio.to_thread(self.check_selection, result)
        return result
