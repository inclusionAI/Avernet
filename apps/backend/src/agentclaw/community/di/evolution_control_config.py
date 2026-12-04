"""Internal service location, never browser login or user configuration."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from injector import inject


@dataclass(frozen=True)
class PublisherScope:
    token_sha256: str
    tenant: str
    namespace: str
    image_prefix: str

    def __post_init__(self):
        if any(
            (self.token_sha256, self.tenant, self.namespace, self.image_prefix)
        ) and not (
            re.fullmatch(r"[0-9a-f]{64}", self.token_sha256)
            and self.tenant.strip() == self.tenant
            and 0 < len(self.tenant) <= 64
            and re.fullmatch(r"[a-z0-9][a-z0-9._-]*", self.namespace)
            and re.fullmatch(
                r"[a-z0-9.-]+(:[0-9]+)?(/[a-z0-9][a-z0-9._-]*)+", self.image_prefix
            )
        ):
            raise ValueError("incomplete or invalid evolution publisher scope")


@dataclass(frozen=True)
class EvolutionControlConfig:
    upstream: str = ""
    timeout_s: float = 30
    builtin_data_tenant: str = ""  # empty disables the built-in operator data channel

    catalog_source: str = "legacy"
    publisher_token_sha256: str = ""
    publisher_tenant: str = ""
    publisher_namespace: str = ""
    publisher_image_prefix: str = ""  # registry/repository namespace, no trailing slash

    evaluator_publisher_token_sha256: str = ""
    evaluator_publisher_tenant: str = ""
    evaluator_publisher_namespace: str = ""
    evaluator_publisher_image_prefix: str = ""

    # One explicitly approved offline smoke lane; never default to a real Bot or image.
    smoke_env: str = ""
    smoke_entity: str = ""
    smoke_bot: str = ""
    smoke_strategy_image: str = ""
    smoke_evaluator_image: str = ""
    worker_token_sha256: str = ""

    meeting_strategy_image: str = ""
    meeting_evaluator_image: str = ""
    meeting_model: str = ""

    def approved_profiles(self) -> dict[str, tuple[str, str, str]]:
        from avernet_evolution.smoke_profiles import PERSONA, MEETING

        pairs = {PERSONA: (self.smoke_strategy_image, self.smoke_evaluator_image, "")}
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
            self.publisher_namespace,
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
        if self.catalog_source not in {"backend", "legacy"}:
            raise ValueError("invalid evolution_control.catalog_source")
        strategy, evaluator = self.strategy_publisher, self.evaluator_publisher
        if strategy.token_sha256 and strategy.token_sha256 == evaluator.token_sha256:
            raise ValueError(
                "strategy and evaluator publishers require separate credentials"
            )
        if any(
            (
                self.smoke_env,
                self.smoke_bot,
                self.smoke_entity,
                self.smoke_strategy_image,
                self.smoke_evaluator_image,
                self.meeting_strategy_image,
                self.meeting_evaluator_image,
                self.meeting_model,
                self.worker_token_sha256,
            )
        ):
            from avernet_evolution.image_identity import pinned_image

            if not (
                self.catalog_source == "backend"
                and self.builtin_data_tenant
                and self.smoke_env in {"dev", "pre"}
                and self.smoke_bot
                and self.smoke_entity
                and re.fullmatch(r"[0-9a-f]{64}", self.worker_token_sha256)
                and self.worker_token_sha256
                not in {strategy.token_sha256, evaluator.token_sha256}
            ):
                raise ValueError("incomplete or invalid offline RSI smoke lane")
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
        if self.upstream:
            url = urlsplit(self.upstream)
            if (
                url.scheme not in {"http", "https"}
                or not url.hostname
                or url.username
                or url.password
                or url.path not in {"", "/"}
                or url.query
                or url.fragment
            ):
                raise ValueError("evolution_control.upstream must be an HTTP(S) origin")
        if not 0 < self.timeout_s <= 120:
            raise ValueError("evolution_control.timeout_s must be in (0, 120]")


class EvolutionControlClientFactory:
    """Per-delivery HTTP client assembly; injectable only at the network edge.

    Clients are closed by the relay's async context manager. Do not add a
    shared cookie jar, ambient proxy, redirect or automatic request retry.
    """

    @inject
    def __init__(self, config: EvolutionControlConfig):
        self.config = config

    def open(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.config.upstream.rstrip("/"),
            timeout=self.config.timeout_s,
            trust_env=False,
            follow_redirects=False,
        )
