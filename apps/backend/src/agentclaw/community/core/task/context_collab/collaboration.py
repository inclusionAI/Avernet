"""Context-collab-owned candidate-scope hooks and Host contracts for the DSL.

These internal collaboration contracts are shared by the engine, business hooks
and DI. They do not extend the platform-wide Plugin API.

Core knows only public discovery or an explicit Bot allowlist. Business meanings
of opaque hook references belong to the installed hook, never to the interpreter.
No private endpoint/credential belongs in arguments or returned evidence.
"""

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable


@dataclass(frozen=True)
class CandidateScope:
    """Public means publicly recruitable Bots, not every Bot in the platform.

    An empty allowlist means nobody is eligible; it MUST NOT mean public search.
    Scope is eligibility only, never proof of runtime readiness or skill activation.
    """

    kind: Literal["public", "allowlist"]
    bot_ids: tuple[str, ...] = ()

    def __post_init__(self):
        if (
            type(self.kind) is not str
            or self.kind not in {"public", "allowlist"}
            or type(self.bot_ids) is not tuple
            or any(
                type(v) is not str or not v.strip() or len(v) > 256
                for v in self.bot_ids
            )
            or len(set(self.bot_ids)) != len(self.bot_ids)
            or self.kind == "public"
            and self.bot_ids
        ):
            raise ValueError("invalid collaboration candidate scope")

    def to_dict(self):
        return {"kind": self.kind, "bot_ids": list(self.bot_ids)}


@dataclass(frozen=True)
class CandidateScopeBinding:
    """Server-side hook name and opaque reference, persisted for restart/recovery.

    `public` with an empty reference is the default for ordinary DSL callers.
    Other references are interpreted only by their named, DI-installed hook.
    These values are not task text, assistant advice or DSL/template parameters.
    """

    hook: str
    reference: str

    def __post_init__(self):
        if (
            type(self.hook) is not str
            or not self.hook.strip()
            or len(self.hook) > 128
            or type(self.reference) is not str
            or len(self.reference) > 256
            or (self.hook == "public" and self.reference != "")
            or (self.hook != "public" and not self.reference.strip())
        ):
            raise ValueError("invalid collaboration candidate scope binding")

    def to_dict(self):
        return {"hook": self.hook, "reference": self.reference}


@runtime_checkable
class CollaborationCandidateScopeHook(Protocol):
    def resolve(
        self, reference: str, *, initiator_type: str, initiator_id: str
    ) -> CandidateScope:
        """Read live eligibility for the persisted binding and original initiator.

        Side-effect free, bounded synchronous query; called outside execution SQL
        locks, including after restart and immediately before new dispatch. The
        initiator is the trusted original principal, NOT an owner inferred from
        task text or the current worker/Bot caller. Validate the business binding
        and access. Return an explicit scope; errors propagate and never widen it.
        The hook must not dispatch, choose collaboration modes or call assistants.
        """
        ...


class CollaborationHostNotReady(RuntimeError):
    """Host certifies it has not attempted ANY provider mutation for this call.

    Only pre-send preparation may raise this. After a send/create/cancel attempt,
    exceptions (including lost acknowledgement) MUST retain UNKNOWN semantics.
    """


@runtime_checkable
class CollaborationHost(Protocol):
    def require(
        self,
        capabilities: tuple[str, ...],
        skills: list[dict],
        roster: list[str],
        context: object,
        *,
        candidate_scope: CandidateScope | None,
    ) -> None:
        """Validate scheduling, Bot identity, candidate scope and active named skills.

        `schedule` means a running pump; `task_commands` means an authenticated
        skill bridge to assigned-task commands, never owner-derived report ingress.
        Missing support rejects admission. A binding name must resolve to one active
        installation with verified runtime mappings unless a trusted task freezes
        repository lookup for missing standard Worker kits. Runtime permissions
        still apply; names alone are not evidence of authorization or delivery.
        Exact source/version is checked only for historical frozen bindings.

        For new work, candidate_scope is explicit: search/plan/recruit/group and
        dispatch MUST stay in its public pool or allowlist, even for explicit
        candidates. Never drop it or search globally on an empty list/failure.
        None is valid ONLY for recorded-route cancel/reconcile/verify/messages:
        losing current eligibility cannot prevent cleanup or evidence reads.
        """
        ...

    async def execute(
        self, kind: str, operation_id: str, payload: dict, context: object
    ) -> dict:
        """Perform one bounded operation outside SQL locks using a persistent key.

        New-work payloads carry `candidate_scope: {kind, bot_ids}`; enforce it
        inside discovery/planning/recruitment, not just in a prompt. Returned Bots
        are independently checked by Core. Unknown delivery never permits resend.
        All effect/verify/reconcile payloads include the trusted positive collet_id
        for same-scope journal/provenance lookup; never derive it from Bot text.
        Delegated select/recruit may use global semantic ranking only to order
        the intersection with a live allowlist, excluding the current delegator.
        They return {participants:[Bot ID,...]} or a confirmed FAILED receipt
        with reason no_matching_candidate for a definitive miss. plan returns
        {kind:stage,objective,acceptance,mode,participants} or
        {kind:finish,evidence_refs:[...]}. group returns an actual shared session
        and exact admitted worker roster (a separate non-executing provider observer
        may originate group sends, but cannot execute or report). dispatch returns {route:{provider,session_id,...}}
        using the group's actual session when grouped. reconcile returns the real
        route, or {resolved:true,result:<original result>} with provider evidence,
        never a new run. verify returns {accepted:true} only after trusted artifact
        provenance/acceptance checks. Other shapes fail closed; failures propagate. Only CollaborationHostNotReady
        certifies no provider effect was attempted and allows claim release.
        """
        ...


@dataclass
class CollaborationSchedulerReadiness:
    """Lifecycle evidence shared with Host, without a Host -> scheduler DI cycle."""

    running: bool = False


@runtime_checkable
class CollaborationArtifactReader(Protocol):
    """Read one scope-validated collaboration artifact for domain projection.

    The implementation owns provenance and tenant/environment checks. It must
    fail for missing, cross-Collet, or tampered manifest evidence; callers never
    infer an artifact body from an `artifact_id` reference.
    """

    def get(self, artifact_id: str, collet_id: int) -> dict:
        """Return the typed artifact manifest, name and bounded content."""
        ...


@runtime_checkable
class CollaborationTaskBridge(Protocol):
    """Internal Service API for deployment-network trusted callers, without auth.

    The server supplies tenant/environment; command.bot_id names an exact frozen
    member for attribution only, NOT authenticated identity. The service checks
    membership, task/attempt fences and immutable UTF-8 artifact provenance.
    Deployment must restrict access to this read/write ingress.
    """

    async def invoke(self, command: dict) -> object: ...
