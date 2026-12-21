"""Manual delegation contract. The server pins the strategy image."""

from dataclasses import dataclass, field

from avernet_evolution.core.evolution_strategy.params_schema import validate
from avernet_evolution.image_identity import pinned_image

from agentclaw.community.core.evolution_catalog.protocols import (
    PinnedRelease,
    PluginSelection,
)


@dataclass(frozen=True)
class Delegation:
    """A deployment-approved pair. Published manifests cannot grant write access."""

    strategy: str
    evaluator: str
    profile: str
    engine: str
    genes: tuple[str, ...]
    max_seconds: int
    callback_key: bytes = field(repr=False)
    legacy_executor: str = ""

    def matches_strategy(self, ref: str) -> bool:
        """The deployment approves an ID. The binding pins a registered version."""
        name, _, version = ref.partition("@")
        return name == self.strategy and bool(version) and "@" not in version

    def matches(self, binding: dict) -> bool:
        return (
            self.matches_strategy(binding["strategy"])
            or binding["evaluator"] == self.evaluator
            or binding["verification_profile"] == self.profile
        )

    def normalize_pins(self, saved: dict) -> dict:
        if (
            self.legacy_executor
            and isinstance(saved, dict)
            and saved.get("executor") == self.legacy_executor
            and saved.get("evaluator") == {"ref": self.evaluator}
        ):
            saved = saved.copy()
            del saved["executor"]
            saved["evaluator"] = {"ref": self.evaluator, "image": ""}
        return saved

    def pins(self, binding, releases, env, tenant):
        if (
            not self.matches_strategy(binding["strategy"])
            or binding["evaluator"] != self.evaluator
            or binding["verification_profile"] != self.profile
            or binding.get("mutation_scope") is not None
            or tuple(binding["allowed_genes"]) != self.genes
            or binding.get("auto_promote_ceiling") is not None
            or binding["budget"]["max_wall_clock_s"] > self.max_seconds
        ):
            raise ValueError("invalid delegated binding")
        release = releases.lookup(
            env, tenant, "strategy", *binding["strategy"].split("@", 1)
        )
        if not release:
            raise ValueError("unapproved delegated release")
        schema = release.get("params_schema")
        params = binding["params"]
        if not schema or validate(params, schema):
            raise ValueError("invalid delegated parameters")
        # Retain strict scalar inputs for existing manifests: JSON Schema accepts
        # whitespace for minLength and considers 1 and 1.0 equivalent constants.
        for name, value in params.items():
            rule = schema.get("properties", {}).get(name, {})
            if (isinstance(value, str) and not value.strip()) or (
                "const" in rule and type(value) is not type(rule["const"])
            ):
                raise ValueError("invalid delegated parameter")
        return PluginSelection(
            PinnedRelease(binding["strategy"], pinned_image(release["runtime"]["image"])),
            PinnedRelease(self.evaluator, ""),
        ).to_pin_dict()
