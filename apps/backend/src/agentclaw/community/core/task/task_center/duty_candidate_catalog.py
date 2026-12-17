"""Environment-local duty identities shared by Relay and task recruitment."""

from types import MappingProxyType

from agentclaw.community.core.task.domain.models import BotCandidate


# Production names are the canonical task selectors. Keep each environment's
# original ordering, labels and descriptions for legacy Relay responses.
_PROD = MappingProxyType(
    {
        "rp_plus": BotCandidate(
            bot_id="20260407_025zmn4f:378611",
            name="RIskProfilePlus BOT",
            description="RP+ platform diagnostics",
        ),
        "uct2": BotCandidate(
            bot_id="20260403_wb2jcaof:328947",
            name="UCT2.0值班助手",
            description="Strategy and dispatch diagnostics",
        ),
        "aliuct": BotCandidate(
            bot_id="20260525_civbnttp:453718",
            name="aliuct值班助手",
            description="UCT/aliuct strategy diagnostics",
        ),
        "featurepro": BotCandidate(
            bot_id="20260407_jmg31orw:152819",
            name="FeaturePro",
            description="Feature creation and verification diagnostics",
        ),
        "penalty": BotCandidate(
            bot_id="20260415_w7wokfyw:323749",
            name="处罚中心官方答疑助手",
            description="Penalty and appeal guidance",
        ),
        "yofa": BotCandidate(
            bot_id="20260724_tilcdwii:272477",
            name="yofa-agent",
            description="Natural-language data and feature generation",
        ),
    }
)
_PRE = MappingProxyType(
    {
        "rp_plus": BotCandidate(
            bot_id="20261020_xa4pi64f:146836",
            name="RiskProfilePlus-任务分身",
            description="RP+平台：securitydataservice 取数、ODPS 回流、View 构建、traceId 诊断",
        ),
        "uct2": BotCandidate(
            bot_id="20261014_dpv2dfuk:35983",
            name="UCT20值班助手",
            description="策略配置 / 切流评估 / Trace 耗时 / 策略下发链路 / 下发链路监控",
        ),
        "aliuct": BotCandidate(
            bot_id="20261014_im6mcv40:35983",
            name="aliuct值班助手",
            description="UCT1.0 / aliuct：策略拦截 / 超时 / 未命中 / 引擎答疑 / 策略仿真",
        ),
        "featurepro": BotCandidate(
            bot_id="20261014_fnr8p3xe:35983",
            name="FeaturePro",
            description="FeaturePro 平台：特征创建/迁移/验证/报错诊断",
        ),
    }
)
_BY_ENV = MappingProxyType({"prod": _PROD, "pre": _PRE})


def duty_candidates(environment: str) -> tuple[BotCandidate, ...]:
    """Return the original local Relay candidates, never another environment."""
    return tuple(_BY_ENV.get(environment, {}).values())


def task_duty_names(environment: str) -> dict[str, str]:
    """Index by full local UUID, not by (potentially ambiguous) display name."""
    return {
        candidate.bot_id: candidate.name for candidate in duty_candidates(environment)
    }


def is_duty_name(name: str) -> bool:
    """An entrant's local alias must not shadow even an unavailable duty Bot."""
    return any(
        bot.name == name for catalog in _BY_ENV.values() for bot in catalog.values()
    )
