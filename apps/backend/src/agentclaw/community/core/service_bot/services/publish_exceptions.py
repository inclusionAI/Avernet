"""Exceptions raised by the service Bot publish domain.

Kept in a dependency-free module so publish service mixins can import the
exceptions without importing ``bot_publish_service`` back and creating a
circular reference for IDEs and static analyzers.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentclaw.community.core.service_bot.repository.models import BotPublishRecord


class BotPublishServiceError(Exception):
    """Bot publish service error."""


class BotNotFoundError(BotPublishServiceError):
    """Bot 不存在错误。"""


class BotNotServiceTypeError(BotPublishServiceError):
    """Bot 不是服务型错误。"""


class PublishAlreadyExistsError(BotPublishServiceError):
    """发布单已存在错误。"""


class PublishNotFoundError(BotPublishServiceError):
    """发布单不存在错误。"""


class EvalEnvBindingNotFoundError(BotPublishServiceError):
    """评测环境绑定不存在错误。

    评测容器为即拉即销（TTL 到期自动销毁），stage=eval 的绑定查询
    未命中（Quality Task 与 default_tag 绑定两条路径均无结果）属于
    调用方可判定的确定性状态（需先创建/重建评测环境），不是服务端
    故障；路由层据此映射 404，避免调用方按 500 瞬态无限重试。
    """


class PublishStatusInvalidError(BotPublishServiceError):
    """发布单状态无效错误。"""


class BotAlreadyServiceTypeError(BotPublishServiceError):
    """Bot 已经是服务型错误。"""


class BotTypeNotSupportedError(BotPublishServiceError):
    """Bot 类型不支持升级错误（如 aicoding 类型）。"""


class UpgradeDraftRestartError(BotPublishServiceError):
    """The successor draft exists, but its runtime restart was not submitted."""

    def __init__(self, draft_record: "BotPublishRecord") -> None:
        self.draft_record = draft_record
        super().__init__("草稿已创建，重启触发失败，请通过草稿重启入口恢复")
