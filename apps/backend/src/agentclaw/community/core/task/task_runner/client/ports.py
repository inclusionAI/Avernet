"""integration Port 契约(对齐 spec §7.4)。transport-agnostic Protocol;组合根选实现。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from agentclaw.community.core.task.domain.models import TaskCallbackData, TaskNode
    from agentclaw.community.core.task.task_runner.client.bcs_http_adapter import (
        BcsCreateGroupRequest as BcsCreateGroupRequest,
        BcsCreateGroupResult as BcsCreateGroupResult,
    )


@dataclass(frozen=True)
class BotFileAttachment:
    """Short-lived download capability. Only pass to the message transport."""

    attachment_id: str
    file_name: str
    url: str = field(repr=False)
    size: int
    sha256: str
    expires_at: int  # Unix milliseconds
    type: Literal["file"] = field(default="file", init=False)


@dataclass(frozen=True)
class BotSendResult:
    """Result of sending a message to a bot: the run id (message handle the
    poller correlates on) and the conversation session_id (used by the workflow
    task_type path)."""

    run_id: str
    session_id: str | None = None


TASK_LOOP_CANDIDATE_PATHS: tuple[str, ...] = (
    "/home/admin/.openclaw/workspace/skills-pool/skills-repo/infra/task-loop/SKILL.md",
    "/home/admin/.openclaw/workspace/skills/skills-repo/infra/task-loop/SKILL.md",
)


@dataclass(frozen=True)
class TaskLoopSkillStatus:
    """Read-only availability check for whether a Bot has task-loop installed."""

    installed: bool
    candidate_paths: tuple[str, ...] = TASK_LOOP_CANDIDATE_PATHS


@runtime_checkable
class TaskLoopSkillAvailabilityPort(Protocol):
    """Check whether the target Bot has task-loop active in SkillCenter DB."""

    def check_task_loop_skill(
        self,
        *,
        bot_id: str,
        owner_id: str | None = None,
    ) -> TaskLoopSkillStatus | None: ...


class BotSessionRuntimeStatus(BaseModel):
    """Live Engine observation, scoped to one run; never Relay task state."""

    model_config = ConfigDict(extra="forbid", strict=True)

    session_id: str
    found: bool
    run_id: str | None = None
    state: Literal["starting", "running", "final", "error", "aborted"] | None = None
    started_at: int | None = Field(default=None, ge=0)
    last_event_seq: int | None = Field(default=None, ge=0)
    reason: str | None = None

    @model_validator(mode="after")
    def validate_observation(self) -> "BotSessionRuntimeStatus":
        if self.found and (
            not self.run_id or self.state is None
            or self.started_at is None or self.last_event_seq is None
        ):
            raise ValueError("A found runtime requires run identity, state and sequence")
        if not self.found and not self.reason:
            raise ValueError("A missing observation requires a reason")
        return self


class OpenApiBotError(RuntimeError):
    """A Bot port operation failed at its external delivery boundary.

    Implementations may expose more specific subclasses, but consumers should
    depend on this transport-neutral error rather than an adapter exception.
    """

    # Classifies a transient delivery failure only. Callers own idempotency,
    # deadlines and retry policy. The adapter never retries on this flag.
    retryable = False


@runtime_checkable
class OpenApiBotPort(Protocol):
    @property
    def api_key_prefix(self) -> str:
        """secbaas allowed-bots URL 路径段(api_key 前缀);派发授权 JOIN 用同一前缀口径。"""
        ...

    async def ensure_grant(self, bot_id: str) -> None: ...
    async def send_message(
        self, *, bot_id: str, message: str, metadata: dict[str, Any],
        message_id: str | None = None,
        attachments: list[BotFileAttachment] | None = None,
    ) -> BotSendResult:
        """Start a Bot run or raise ``OpenApiBotError`` on delivery failure."""
        ...
    async def get_session_runtime_status(
        self, session_id: str, *, bot_id: str | None = None,
        lifecycle_stage: str | None = None,
    ) -> BotSessionRuntimeStatus:
        """Read activity through BaaS; no Engine URL or recovery ticket is exposed."""
        ...

    async def get_run(self, run_id: str, *, redact: bool = False) -> dict[str, Any]:
        """Use redact=True when results may echo attachments or private inputs."""
        ...
    async def cancel_run(self, run_id: str) -> None:
        """Best-effort abort an in-flight BaaS run in its existing session."""
        ...
    async def get_session_messages(
        self,
        session_id: str,
        *,
        limit: int = 50,
        bot_id: str | None = None,
        lifecycle_stage: str | None = None,
    ) -> list[Any]:
        """读引擎侧会话(OpenClaw 等)的消息列表。

        BaaS Open API ``GET /openapi/v1/sessions/{session_id}/messages``(Bearer
        api_key,与 ``send_message`` 同款 base_url+key——会话即该链创建,鉴权面=
        派发面:同一个 ``validate_policy`` gate,凡派发成功过的 bot 读回必过)。
        ``bot_id`` 可选 query(复合 ``bot_id:owner_id`` 形态,同 ``send_message``
        寻址);``None`` → BaaS 按 api_key 默认解析(仅 app_type=bot 的 key)。
        返回 ``data.messages`` 原始 dict 列表(每条带 role/content,由服务端
        excerpt builder 统一裁形)。注意 BaaS 对引擎 list 做 head-slice,
        「最近 N 条」的方向性以引擎实际排序为准(联调验证项)。"""
        ...
    async def send_and_wait_async(
        self,
        *,
        bot_id: str,
        message: str,
        metadata: dict[str, Any] | None = None,
        timeout: float = 180.0,
        poll_interval: float = 2.0,
    ) -> dict[str, Any]: ...
    async def grant(self, *, bcs_bot_id: str, cookie: str, referer: str) -> None: ...
    async def revoke(self, *, bcs_bot_id: str, cookie: str, referer: str) -> None: ...


@runtime_checkable
class BcsBotIdentityResolver(Protocol):
    """把任务领域的产品 Bot ID 解析为 BCS 使用的稳定 ``bot_id:entity_id`` 身份。

    已限定的外部身份保持不变；裸产品 ID 必须先解析唯一 Bot。"""

    def resolve_many(self, product_bot_ids: list[str]) -> dict[str, str]: ...


@runtime_checkable
class BcsClientPort(Protocol):
    async def create_group(
        self, req: "BcsCreateGroupRequest"
    ) -> "BcsCreateGroupResult": ...
    async def create_session(
        self,
        group_id: str,
        *,
        bootstrap_prompt: str | None = None,
        idempotency_key: str | None = None,
    ) -> str: ...
    async def get_group(self, group_id: str) -> dict[str, Any]: ...
    async def get_session_messages(
        self, session_id: str, *, limit: int = 50, since_msg_id: str | None = None,
        caller_bearer: str | None = None, include_pending: bool = False,
        before: int | None = None,
    ) -> list[Any]: ...
    async def query_message_deliveries(
        self, session_id: str, *, message_ids: list[str],
        caller_bearer: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read existing delivery facts as the same authenticated participant."""
        ...
    async def cancel_message_delivery(
        self,
        session_id: str,
        *,
        message_id: str,
        delivery_id: str,
        caller_bearer: str,
    ) -> list[dict[str, Any]]:
        """Cancel the ORIGINAL managed member delivery as its session participant.

        Returns provider cancellation observations, not proof of termination.
        Callers must query the same delivery and require terminal evidence.
        """
        ...

    # ``caller_bearer``:会话历史读口有参与者级 ACL("valid Human identity or
    # Bot token is required")——服务 HMAC 签名不足。传入持有者 bot 的
    # session_token 时 HTTP 实现携带 ``Authorization: Bearer``(同 ``create_group``
    # 的 caller 身份手法);``None`` → 仅服务签名(旧语义,401 由调用方降级)。
    async def start_state_machine_run(
        self,
        group_id: str,
        *,
        definition_yaml: str | None,
        definition_ref: dict[str, Any] | None,
        session_id: str | None,
        input: dict[str, Any],
    ) -> str: ...
    async def get_state_machine_run(self, run_id: str) -> dict[str, Any]: ...
    async def validate_definition(self, definition_yaml: str) -> None: ...
    async def send_session_chat(
        self,
        session_id: str,
        *,
        message: str,
        caller_bearer: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Send one continuation message into an existing BCS session.

        The session id and membership stay authoritative; this port never creates
        a group or session and never rewrites the task node identity.
        """
        ...

    async def send_message_a2a(
        self,
        *,
        target_bot_id: str,
        target_user_id: str,
        message: str,
        session_id: str | None = None,
        caller_bearer: str | None = None,
        idempotency_key: str | None = None,
    ) -> BotSendResult:
        """BCS A2A(bot↔bot 1:1)异步消息:``POST /bots/{target_bot_id}:{target_user_id}/chat-async``。

        发送方身份由 ``caller_bearer``(发起 bot 的 BCS session_token,作
        ``Authorization: Bearer``,BCS 据此把 caller 解析成该 bot)表达——与
        ``create_group.caller_bot_token`` / ``get_session_messages.caller_bearer`` 同一手法;
        目标用 ``bot_id:owner_id`` 寻址。``session_id`` 原样作 BCS session_key(多轮复用)。
        """
        ...
    async def get_chat_run(
        self,
        run_id: str,
        *,
        since_version: int = 0,
        wait_ms: int = 0,
        caller_bearer: str | None = None,
    ) -> dict[str, Any]: ...
    def task_callback_url(self) -> str:
        """Return the callback origin used by task event subscriptions."""
        ...


@runtime_checkable
class BcsSessionFilesPort(Protocol):
    """Read ready file metadata from a BCS session workspace."""

    async def list_files(
        self,
        session_id: str,
        *,
        prefix: str | None = None,
        status: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
        caller_bearer: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]: ...


@runtime_checkable
class ApiKeyProvider(Protocol):
    @property
    def api_key(self) -> str: ...
    @property
    def api_key_prefix(self) -> str: ...
    @property
    def base_url(self) -> str: ...
    @property
    def cookie(self) -> str: ...
    @property
    def referer(self) -> str: ...


@runtime_checkable
class TaskContextBuilder(Protocol):
    def build(self, task_id: str, node_id: str) -> dict[str, Any]: ...


@runtime_checkable
class PromptFormatter(Protocol):
    def format_execute(self, context: dict[str, Any], node: "TaskNode") -> str: ...
    def format_verify(self, context: dict[str, Any], node: "TaskNode") -> str: ...


@runtime_checkable
class ResultSink(Protocol):
    async def report_result(self, data: "TaskCallbackData") -> None: ...
