"""Resolve immutable plugin versions for an entire Bot configuration before its CAS."""

from typing import Any

from agentclaw.community.core.evolution_catalog.protocols import (
    EvolutionCatalogServiceProtocol,
)
from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionBindingRepositoryProtocol,
)
from agentclaw.community.utils.env_utils import get_current_env
from injector import inject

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
        native_image: str = "",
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
                pins[ident] = self.catalog.resolve_pair(
                    tenant, entry["strategy"], entry["evaluator"]
                ).to_pin_dict()
                continue
            previous = self.repo.get(get_current_env(), tenant, entity, bot)
            if previous and entry in previous["bindings"] and ident in previous["pins"]:
                pins[ident] = clawevolve.normalize_pins(previous["pins"][ident])
                continue
            release = next(
                (item for item in self.catalog.list_strategy_releases(tenant).strategies
                 if f"{item.id}@{item.version}" == clawevolve.STRATEGY),
                None,
            )
            if not native_image or release is None:
                raise ValueError("ClawEvolve unavailable")
            clawevolve.validate_native(entry, release.params_schema)
            pins[ident] = clawevolve.selection(native_image).to_pin_dict()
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
