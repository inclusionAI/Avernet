"""Host capabilities for the opt-in collaboration DSL, not another product API.

All keys are persistent operation identities. Implementations MUST validate Bot
identity, product scope and exact skill activation, and honor isolated namespaces.
Unknown delivery is never permission to send again. ``dispatch`` returns a real
provider route; ``reconcile`` returns evidence about that same operation, not a
new run. ``verify`` validates artifact provenance/acceptance, not model self-report.
Group creation must return an actual shared session and its admitted roster.
No private endpoint/credential belongs in the arguments or returned evidence.
"""

from typing import Protocol, runtime_checkable


@runtime_checkable
class CollaborationHost(Protocol):
    def require(
        self,
        capabilities: tuple[str, ...],
        skills: list[dict],
        roster: list[str],
        context: object,
    ) -> None:
        """Raise if scheduling/identity/skills or any requested capability is absent.

        `schedule` means a running host pump for this trusted scope;
        `task_commands` means an authenticated Bot skill bridge to the runtime's
        assigned-task commands (never the legacy owner-derived report ingress).
        Missing either must reject admission. No capability flag can replace the
        host's actual integration/activation checks.

        Called both at admission and for dynamically selected recipients. A name
        alone is not skill activation evidence; exact source/version is required.
        """
        ...

    async def execute(
        self, kind: str, operation_id: str, payload: dict, context: object
    ) -> dict:
        """Perform one bounded operation outside SQL locks.

        kinds: select, recruit, plan, group, dispatch, verify, cancel, reconcile,
        interact, messages. select/recruit return {participants:[Bot ID,...]};
        plan returns {kind:stage, objective, acceptance, mode, participants} or
        {kind:finish,evidence_refs:[...]}. group returns {session_id,participants}.
        dispatch returns {route:{provider,session_id,...}} and group dispatch
        must return that group's actual shared session. Reconcile for a delivery
        returns its real route; for other operations it returns
        {resolved:true,result:<original result>} only with provider evidence. verify returns {accepted:true}
        only after trusted artifact/acceptance checks. All other shapes fail closed.
        Installed infrastructure failures propagate; do not return fake success.
        """
        ...
