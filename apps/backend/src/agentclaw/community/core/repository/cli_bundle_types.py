"""Current managed CLI bundle pointer values."""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True, slots=True)
class CliBundleRecord:
    tenant: str
    env: str
    bot_pk: int
    stage: str
    platform_key: str
    bundle_sha256: str
    oss_key: str
    compression: str
    size_bytes: int
    cli_codes: tuple[str, ...]
    bundled_at: datetime | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "stage", self.stage.upper())
        object.__setattr__(self, "cli_codes", tuple(sorted(set(self.cli_codes))))
