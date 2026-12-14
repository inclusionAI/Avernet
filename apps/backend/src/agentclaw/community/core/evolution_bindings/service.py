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

from . import clawevolve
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
        *,
        allow_native: bool = False,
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
            if not clawevolve.reserved(entry):
                pins[ident] = asdict(
                    self.catalog.resolve_pair(
                        tenant, entry["strategy"], entry["evaluator"]
                    )
                )
                continue
            if not allow_native:
                previous = self.repo.get(get_current_env(), tenant, entity, bot)
                if (
                    not previous
                    or entry not in previous["bindings"]
                    or previous["pins"].get(ident) != clawevolve.PINS
                ):
                    raise ValueError("ClawEvolve unavailable")
            clawevolve.validate_native(entry)
            pins[ident] = clawevolve.PINS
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
