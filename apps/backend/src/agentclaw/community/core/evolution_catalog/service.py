"""Register metadata only: no plugin imports, image pulls, or sandbox clients."""

from typing import Any

from avernet_evolution import evaluation_release, strategy_release
from avernet_evolution.control_contract import (
    EvaluatorCatalog,
    EvaluatorCatalogItem,
    StrategyCatalog,
    StrategyCatalogItem,
)
from injector import inject

from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionReleaseRepositoryProtocol,
)
from agentclaw.community.utils.env_utils import get_current_env

from .protocols import (
    EvolutionCatalogServiceProtocol,
    PinnedRelease,
    PluginSelection,
    ReleaseKind,
    ReleaseNotFound,
    ReleaseOutsideScope,
)


class EvolutionCatalogService(EvolutionCatalogServiceProtocol):
    @inject
    def __init__(self, releases: EvolutionReleaseRepositoryProtocol):
        self.releases = releases

    def register(
        self,
        tenant: str,
        namespace: str | tuple[str, ...],
        image_prefix: str,
        kind: ReleaseKind,
        payload: dict[str, Any],
    ) -> bool:
        validator = {
            "strategy": strategy_release.validated_descriptor,
            "evaluator": evaluation_release.validated_descriptor,
        }[kind]
        verified = validator(payload)
        record = verified["registration"]
        owner, _, _ = record["id"].partition("/")
        image = record["runtime"]["image"]
        namespaces = (namespace,) if isinstance(namespace, str) else namespace
        if owner not in namespaces or not image.startswith(image_prefix + "/"):
            raise ReleaseOutsideScope
        return self.releases.insert(get_current_env(), tenant, verified)

    def list_strategy_releases(self, tenant: str) -> StrategyCatalog:
        records = self.releases.registrations(get_current_env(), tenant, "strategy")
        # Registration is not conformance or run admission. Never project runtime metadata.
        return StrategyCatalog(
            strategies=[
                StrategyCatalogItem(
                    id=r["id"],
                    version=r["version"],
                    needs=r["needs"],
                    params_schema=r.get("params_schema"),
                    mutation_capability=r.get("mutation_capability"),
                    enabled=False,
                    conformance="pending",
                )
                for r in sorted(records, key=lambda r: (r["id"], r["version"]))
            ]
        )

    def list_evaluator_releases(self, tenant: str) -> EvaluatorCatalog:
        records = self.releases.registrations(get_current_env(), tenant, "evaluator")
        return EvaluatorCatalog(
            evaluators=[
                EvaluatorCatalogItem(
                    id=r["id"],
                    version=r["version"],
                    gene=r["gene"],
                    enabled=False,
                    conformance="pending",
                )
                for r in sorted(records, key=lambda r: (r["id"], r["version"]))
            ]
        )

    def resolve_pair(
        self, tenant: str, strategy: str, evaluator: str
    ) -> PluginSelection:
        env = get_current_env()

        def pin(kind: ReleaseKind, ref: str) -> PinnedRelease:
            plugin_id, _, version = ref.partition("@")
            record = self.releases.lookup(env, tenant, kind, plugin_id, version)
            if record is None:
                raise ReleaseNotFound
            runtime = record["runtime"]
            return PinnedRelease(
                ref,
                runtime["image"],
                bundle_uri=runtime.get("bundle_uri"),
                bundle_sha256=runtime.get("bundle_sha256"),
            )

        return PluginSelection(pin("strategy", strategy), pin("evaluator", evaluator))
