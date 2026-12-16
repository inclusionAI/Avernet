"""Deployment-owned RSI publisher scopes and sandbox execution admission."""

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentclaw.community.core.repository.protocols.evolution import EvolutionReleaseRepositoryProtocol


@dataclass(frozen=True)
class PublisherScope:
    token_sha256: str
    tenant: str
    namespace: str | tuple[str, ...]
    image_prefix: str

    def __post_init__(self):
        names = (self.namespace,) if isinstance(self.namespace, str) else self.namespace
        if any(
            (self.token_sha256, self.tenant, self.namespace, self.image_prefix)
        ) and not (
            re.fullmatch(r"[0-9a-f]{64}", self.token_sha256)
            and self.tenant.strip() == self.tenant
            and 0 < len(self.tenant) <= 64
            and names
            and all(
                isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]*", name)
                for name in names
            )
            and re.fullmatch(
                r"[a-z0-9.-]+(:[0-9]+)?(/[a-z0-9][a-z0-9._-]*)+", self.image_prefix
            )
        ):
            raise ValueError("incomplete or invalid evolution publisher scope")


@dataclass(frozen=True)
class EvolutionControlConfig:
    builtin_data_tenant: str = ""  # tenant admitted for sandbox runs

    catalog_source: str = "disabled"
    publisher_token_sha256: str = ""
    publisher_tenant: str = ""
    publisher_namespace: str | list[str] | tuple[str, ...] = ""
    publisher_image_prefix: str = ""  # registry/repository namespace, no trailing slash

    evaluator_publisher_token_sha256: str = ""
    evaluator_publisher_tenant: str = ""
    evaluator_publisher_namespace: str = ""
    evaluator_publisher_image_prefix: str = ""

    # One explicitly approved offline smoke lane; never default to a real Bot or image.
    smoke_env: str = ""
    smoke_entity: str = ""
    smoke_bot: str = ""
    allow_all_bots_in_smoke_env: bool = False
    smoke_strategy_image: str = ""
    smoke_evaluator_image: str = ""

    meeting_strategy_image: str = ""
    meeting_evaluator_image: str = ""
    meeting_model: str = ""

    clawevolve_image: str = ""
    clawevolve_callback_sha256: str = ""
    clawevolve_space: str = ""
    clawevolve_enabled: bool = False
    # Explicit pre-release opt-in. The version is fixed in the native contract.
    clawevolve_catalog_repo: str = ""

    def resolve_native(
        self, releases: "EvolutionReleaseRepositoryProtocol", *, space: str
    ) -> "EvolutionControlConfig":
        if not self.clawevolve_catalog_repo or not self.clawevolve_enabled:
            return self
        from agentclaw.community.core.evolution_bindings.clawevolve import STRATEGY

        record = releases.lookup(
            self.smoke_env, self.builtin_data_tenant, "strategy", *STRATEGY.split("@")
        )
        image = (record or {}).get("runtime", {}).get("image")
        if not space.strip() or not isinstance(image, str) or not re.fullmatch(
            re.escape(self.clawevolve_catalog_repo) + r"@sha256:[0-9a-f]{64}", image
        ):
            return replace(self, clawevolve_enabled=False)
        return replace(
            self, clawevolve_catalog_repo="", clawevolve_image=image, clawevolve_space=space
        )

    def native_allowed(self, env, tenant, bot, user_id) -> bool:
        return bool(
            self.clawevolve_enabled
            and user_id
            and user_id == bot.current_owner_id
            and (env, tenant, bot.entity_id, bot.bot_id)
            == (
                self.smoke_env,
                self.builtin_data_tenant,
                self.smoke_entity,
                self.smoke_bot,
            )
        )

    def approved_profiles(self) -> dict[str, tuple[str, str, str]]:
        from avernet_evolution.smoke_profiles import MEETING, PERSONA

        pairs = {}
        if self.smoke_strategy_image:
            pairs[PERSONA] = (self.smoke_strategy_image, self.smoke_evaluator_image, "")
        if self.clawevolve_enabled and self.clawevolve_image:
            pairs["clawevolve-delegate@1"] = (self.clawevolve_image, "", "")
        if self.meeting_model:
            pairs[MEETING] = (
                self.meeting_strategy_image,
                self.meeting_evaluator_image,
                self.meeting_model,
            )
        return pairs

    @property
    def strategy_publisher(self) -> PublisherScope:
        return PublisherScope(
            self.publisher_token_sha256,
            self.publisher_tenant,
            tuple(self.publisher_namespace)
            if isinstance(self.publisher_namespace, list)
            else self.publisher_namespace,
            self.publisher_image_prefix,
        )

    @property
    def evaluator_publisher(self) -> PublisherScope:
        return PublisherScope(
            self.evaluator_publisher_token_sha256,
            self.evaluator_publisher_tenant,
            self.evaluator_publisher_namespace,
            self.evaluator_publisher_image_prefix,
        )

    def __post_init__(self):
        if self.catalog_source not in {"backend", "disabled"}:
            raise ValueError("invalid evolution_control.catalog_source")
        if not isinstance(self.publisher_namespace, (str, list, tuple)) or not isinstance(
            self.evaluator_publisher_namespace, str
        ):
            raise ValueError("invalid publisher namespace")
        strategy, evaluator = self.strategy_publisher, self.evaluator_publisher
        if strategy.token_sha256 and strategy.token_sha256 == evaluator.token_sha256:
            raise ValueError(
                "strategy and evaluator publishers require separate credentials"
            )
        if self.clawevolve_enabled:
            from avernet_evolution.image_identity import pinned_image

            if not self.clawevolve_catalog_repo:
                pinned_image(self.clawevolve_image)
            if not re.fullmatch("[a-f0-9]{64}", self.clawevolve_callback_sha256):
                raise ValueError("Missing callback identity")
        if self.clawevolve_catalog_repo:
            if self.smoke_env != "pre" or self.clawevolve_image or not self.builtin_data_tenant:
                raise ValueError("catalog delegation requires the pre-release lane")
            from avernet_evolution.image_identity import pinned_image

            pinned_image(self.clawevolve_catalog_repo + "@sha256:" + "0" * 64)
        elif self.clawevolve_enabled and not self.clawevolve_space.strip():
            raise ValueError("missing ClawEvolve space")
        if self.allow_all_bots_in_smoke_env and self.smoke_env not in {"dev", "pre"}:
            raise ValueError(
                "allow_all_bots_in_smoke_env is only allowed when smoke_env is dev or pre"
            )
        if any(
            (
                self.clawevolve_space,
                self.smoke_env,
                self.smoke_bot,
                self.smoke_entity,
                self.smoke_strategy_image,
                self.smoke_evaluator_image,
                self.meeting_strategy_image,
                self.meeting_evaluator_image,
                self.meeting_model,
            )
        ):
            from avernet_evolution.image_identity import pinned_image

            if not (
                self.catalog_source == "backend"
                and self.builtin_data_tenant
                and (
                    self.smoke_env in {"dev", "pre"}
                    or (
                        self.smoke_env == "prod"
                        and self.clawevolve_enabled
                        and not any((self.smoke_strategy_image, self.smoke_evaluator_image,
                                     self.meeting_strategy_image, self.meeting_evaluator_image,
                                     self.meeting_model))
                    )
                )
                and self.smoke_bot
                and self.smoke_entity
            ):
                raise ValueError("incomplete or invalid offline RSI smoke lane")
            if (self.clawevolve_space or self.clawevolve_catalog_repo) and not any(
                (
                    self.smoke_strategy_image,
                    self.smoke_evaluator_image,
                    self.meeting_strategy_image,
                    self.meeting_evaluator_image,
                    self.meeting_model,
                )
            ):
                return
            pinned_image(self.smoke_strategy_image)
            pinned_image(self.smoke_evaluator_image)
            if any(
                (
                    self.meeting_strategy_image,
                    self.meeting_evaluator_image,
                    self.meeting_model,
                )
            ):
                pinned_image(self.meeting_strategy_image)
                pinned_image(self.meeting_evaluator_image)
                if not re.fullmatch(
                    r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}", self.meeting_model
                ):
                    raise ValueError("pinned meeting model required")
