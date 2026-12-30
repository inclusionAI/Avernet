"""Server-supplied admission, target and evaluation settings for mounted runs."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field


BOT_EVALUATION_SECONDS = 4 * 3600 + 30 * 60
BOT_KEYWORDS = "bot-keywords@1.0.0"


def bot_evaluation_profiles(evaluator_ref: str) -> dict[str, dict]:
    return {
        BOT_KEYWORDS: {
            "kind": "bot",
            "total": None,
            "timeout_s": BOT_EVALUATION_SECONDS,
            "evaluator_ref": evaluator_ref,
        }
    }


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
    # Deprecated constructor slot only. Approval requires a registered profile.
    bot_review_conditions: frozenset[str] = frozenset()
    dataset_sources: tuple[tuple[str, str, str], ...] = ()
    target_sources: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    strategy_model: str = ""
    shared_bot_profiles: Mapping[str, str] = field(default_factory=dict)
    dynamic_bot_targets: bool = False
    self_service_bot_profile: str = ""
    self_service_max_active_runs: int = 3
    bot_run_defaults: dict = field(default_factory=dict)
    bot_strategy_sources: Mapping[str, str] = field(default_factory=dict)
    repo_run_defaults: dict = field(default_factory=dict)
    repo_task_template: dict = field(default_factory=dict)
    experiment_templates: Mapping[str, dict] = field(default_factory=dict)
    normalize_task_scope: Callable | None = None
    snapshot_aliases: Mapping[str, str] = field(default_factory=dict)

    def default_evaluator_ref(self, kind: str) -> str:
        if kind == "bot" and BOT_KEYWORDS in self.profiles:
            return self.profiles[BOT_KEYWORDS]["evaluator_ref"]
        # Older mounts can still supply a custom runtime profile name.
        return self.profiles[self.approval_profiles[kind]]["evaluator_ref"]
