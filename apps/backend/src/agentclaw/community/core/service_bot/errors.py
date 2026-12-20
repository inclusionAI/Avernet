"""Stable public-facing errors raised by the service-Bot domain."""


class ServicePublicationError(Exception):
    """Base error for service-publication orchestration."""


class ServicePublicationNotFoundError(ServicePublicationError):
    """The Bot/publication pair is absent or hidden from the caller."""


class ServicePublicationConflictError(ServicePublicationError):
    """The requested action conflicts with the publication's current state."""


class ServicePublicationRollbackConflictError(ServicePublicationConflictError):
    """Rollback is refused for a controlled, client-visible reason.

    回滚不可受理（状态白名单或领域 can_rollback 条件组拒绝）。受控原因经
    回滚路由的 except 分支 + ``error_response_for(409, str(exc))`` 透传到
    公共信封 message（领域条件拒绝与 can-rollback 读接口的 reason 同源，
    状态白名单拒绝则具体指出当前状态）；本类仍属 conflict 族——若逃逸至
    @envelope_errors，会按父类固定文案映射为同状态码的通用 409，
    不改变错误类与状态码契约。
    """


class ServicePublicationStaleVersionError(ServicePublicationError):
    """The addressed publication record is not the chain's latest record.

    退回草稿的版本最新性守卫拒绝（OpenSpec add-reset-draft-newer-version-guard）：
    版本链已前移时旧失败记录翻回草稿会产生被「新者胜」机制静默忽略的
    僵尸草稿。独立于 :class:`ServicePublicationConflictError` —— 公共信封
    需要透传携带版本号的守卫原因，不能落进 conflict 族的固定文案映射。
    """


class ServicePublicationLockedError(ServicePublicationError):
    """A collaborative draft write was attempted without holding its lock."""


class ServicePublicationUnsupportedError(ServicePublicationError):
    """The Bot cannot participate in the service publication lifecycle."""


class ServiceContainerNotFoundError(ServicePublicationError):
    """The addressed service-Bot container is absent or hidden."""


class ServiceContainerConflictError(ServicePublicationError):
    """The container operation conflicts with its current runtime state."""


class ServiceContainerUpstreamError(ServicePublicationError):
    """The runtime provider failed while serving a container operation."""


class ServicePublishWorkflowNotFoundError(ServicePublicationError):
    """The addressed BaaS publish workflow is absent or hidden from the caller.

    Distinct from :class:`ServicePublicationNotFoundError`: that type reports
    a local Bot/publication pair that does not exist, while this one relays the
    upstream BaaS provider's own "publish workflow not found" answer.
    """


class ServicePublishUpstreamError(ServicePublicationError):
    """The BaaS provider failed while serving a publish-progress query."""


class ServicePublicationGateBlockedError(ServicePublicationError):
    """The release is blocked by the unified service-Bot evaluation gate."""

    def __init__(self, gate_result: dict[str, object]):
        self.gate_result = dict(gate_result)
        super().__init__(
            str(self.gate_result.get("display_message") or "评测未通过，无法推进发布")
        )


class BotRetirementError(Exception):
    """Administrative retirement refusal; code is an adapter-neutral error category."""

    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


class ServicePublicationGatePendingError(ServicePublicationError):
    """The unified evaluation gate has a decision still in progress."""

    def __init__(self, gate_result: dict[str, object]):
        self.gate_result = dict(gate_result)
        super().__init__(
            str(self.gate_result.get("display_message") or "评测认证处理中，请稍后再试")
        )


class ServiceBotScaleNotAllowedError(ServicePublicationError):
    """The service Bot is not allowlisted or has invalid scale capacity config."""

    def __init__(self, message: str, *, reason: str = "not_allowed") -> None:
        super().__init__(message)
        self.reason = reason


class ServiceBotScaleCapacityExceededError(ServicePublicationError):
    """The requested scale count exceeds the Bot's configured CPU capacity."""

    def __init__(self, message: str, *, reason: str = "capacity_exceeded") -> None:
        super().__init__(message)
        self.reason = reason
