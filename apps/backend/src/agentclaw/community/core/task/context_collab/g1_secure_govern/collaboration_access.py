"""Explicit, injected product namespaces. A request string is not a grant."""

from dataclasses import dataclass

from agentclaw.community.core.errors import Forbidden
from .actor_context import ActorContext
from ..l2_agent_network.network_refs import PrincipalRef


@dataclass(frozen=True)
class CollaborationGrantPolicy:
    product_members: tuple[tuple[str, tuple[PrincipalRef, ...]], ...] = ()
    product_managers: tuple[tuple[str, tuple[PrincipalRef, ...]], ...] = ()
    system_installers: tuple[PrincipalRef, ...] = ()

    def check_product(self, product_key: str, actor: ActorContext, *, manage=False):
        grants = dict(self.product_managers if manage else self.product_members)
        if actor.actor not in grants.get(product_key, ()):
            raise Forbidden("collaboration product authorization is required")

    def check_template(self, origin: str, owner: str, actor: ActorContext):
        if origin == "system":
            if owner or actor.actor not in self.system_installers:
                raise Forbidden("system template installer authorization is required")
        elif origin == "product_custom" and owner:
            self.check_product(owner, actor, manage=True)
        else:
            raise Forbidden("invalid collaboration template authority")
