"""Resolve immutable plugin versions for an entire Bot configuration before its CAS."""

from typing import Any

from agentclaw.community.core.evolution_catalog.protocols import (
    EvolutionCatalogServiceProtocol,
)
from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionBindingRepositoryProtocol,
    EvolutionReleaseRepositoryProtocol,
)
from agentclaw.community.utils.env_utils import get_current_env
from injector import inject

from .delegation import Delegation
from .models import BindingDraft
from .protocols import EvolutionBindingServiceProtocol


class EvolutionBindingService(EvolutionBindingServiceProtocol):
    @inject
    def __init__(
        self,
        repo: EvolutionBindingRepositoryProtocol,
        releases: EvolutionReleaseRepositoryProtocol,
        catalog: EvolutionCatalogServiceProtocol,
    ):
        self.repo = repo
        self.releases = releases
        self.catalog = catalog

    def read_binding_draft(self, tenant: str, entity: str, bot: str) -> dict[str, Any]:
        record = self.repo.get(get_current_env(), tenant, entity, bot)
        if record is None:
            return {"bindings": [], "etag": "", "state": "draft"}
        return {
            "bindings": record["bindings"],
            "etag": record["etag"],
            "state": "draft",
        }

    def replace_binding_draft(
        self,
        tenant: str,
        entity: str,
        bot: str,
        actor: str,
        etag: str,
        entries: list[dict[str, Any]],
        *,
        delegation: Delegation | None = None,
        can_delegate: bool = False,
    ) -> dict[str, Any]:
        if not actor or len(actor) > 256:
            raise ValueError("invalid audit actor")
        drafts = [BindingDraft.model_validate(entry) for entry in entries]
        if len({draft.id for draft in drafts}) != len(drafts):
            raise ValueError("duplicate binding id")
        bindings = [draft.model_dump(mode="json") for draft in drafts]
        pins = {}
        for entry in bindings:
            ident = entry["id"]
            if not delegation or not delegation.matches(entry):
                pins[ident] = self.catalog.resolve_pair(
                    tenant, entry["strategy"], entry["evaluator"]
                ).to_pin_dict()
                continue
            previous = self.repo.get(get_current_env(), tenant, entity, bot)
            if previous and entry in previous["bindings"] and ident in previous["pins"]:
                pins[ident] = delegation.normalize_pins(previous["pins"][ident])
                continue
            if not can_delegate:
                raise ValueError("delegation unavailable")
            pins[ident] = delegation.pins(entry, self.releases, get_current_env(), tenant)
        revision = self.repo.replace(
            get_current_env(),
            tenant,
            entity,
            bot,
            actor,
            etag,
            {"bindings": bindings, "pins": pins},
        )
        return {"bindings": bindings, "etag": revision, "state": "draft"}
