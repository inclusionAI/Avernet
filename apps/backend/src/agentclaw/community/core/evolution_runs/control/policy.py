"""Server-supplied admission, target and evaluation settings for mounted runs."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class MountedPolicy:
    enabled: bool
    operators: frozenset[str]
    publishers: frozenset[str]
    scopes: Mapping[str, str]
    protocols: Mapping[str, str]
    templates: Mapping[str, str]
    mount_profiles: Mapping[str, str]
    profiles: Mapping[str, dict]
    approval_profiles: Mapping[str, str]
    template_pins: Mapping[str, str]
    allowed_refs: frozenset[str]
    repository: str
    validate_scope: Callable[[list[str]], None]
    bot_targets: Mapping[str, str]
    bot_target_path: str
    strategy_identity: str
    runtime_pin: str
    mount_id: str
    temporary_bots: bool
    pr_delivery: bool
    snapshot_ref: str = ""
    snapshot_repositories: tuple[str, ...] = ()
    strategy_timeout_s: int = 3600
    max_strategy_timeout_s: int = 10800
    bot_judge_models: frozenset[str] = frozenset()
    bot_review_conditions: frozenset[str] = frozenset()
