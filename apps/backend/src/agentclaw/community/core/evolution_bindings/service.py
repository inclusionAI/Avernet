"""Resolve immutable plugin versions for an entire Bot configuration before its CAS."""

from dataclasses import asdict
from typing import Any

from injector import inject

from agentclaw.community.core.evolution_catalog.protocols import (
    EvolutionCatalogServiceProtocol,
)
from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionBindingRepositoryProtocol,
)
from agentclaw.community.utils.env_utils import get_current_env

from .models import BindingDraft
from .protocols import EvolutionBindingServiceProtocol


class EvolutionBindingService(EvolutionBindingServiceProtocol):
    @inject
    def __init__(
        self,
        repo: EvolutionBindingRepositoryProtocol,
        catalog: EvolutionCatalogServiceProtocol,
    ):
        self.repo = repo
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
    ) -> dict[str, Any]:
        if not actor or len(actor) > 256:
            raise ValueError("invalid audit actor")
        drafts = [BindingDraft.model_validate(entry) for entry in entries]
        if len({draft.id for draft in drafts}) != len(drafts):
            raise ValueError("duplicate binding id")
        pins = {
            draft.id: asdict(
                self.catalog.resolve_pair(tenant, draft.strategy, draft.evaluator)
            )
            for draft in drafts
        }
        bindings = [draft.model_dump(mode="json") for draft in drafts]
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
