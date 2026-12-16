"""Bot Run Repository Protocol

定义 Bot Run 持久化存储的接口契约。
"""

from typing import Any, Protocol, runtime_checkable

from ._record import BotRunRecord


@runtime_checkable
class BotRunRepository(Protocol):
    """Bot Run Repository Protocol

    定义 Bot Run 持久化存储的接口契约。
    """

    def insert_run(
        self,
        *,
        run_id: str,
        bot_id: str,
        api_key_prefix: str,
        message_long: str,
        metadata: dict[str, Any] | None,
        external_task_id: str | None = None,
    ) -> str:
        """插入运行记录

        Args:
            run_id: 运行ID (UUID)
            bot_id: Bot ID
            api_key_prefix: API Key 前缀（用于审计）
            message_long: 用户消息（长文本）
            metadata: 可选的元数据

        Returns:
            run_id
        """
        ...

    def get_run_id_by_external_task_id(self, external_task_id: str) -> str | None:
        """Resolve a protocol task ID to the BaaS-owned run ID."""
        ...

    def get_by_run_id(self, run_id: str) -> BotRunRecord | None:
        """根据 run_id 查询

        Args:
            run_id: 运行ID

        Returns:
            BotRunRecord 或 None
        """
        ...

    def update_status(self, run_id: str, status: str) -> None:
        """更新状态

        Args:
            run_id: 运行ID
            status: 新状态 (PENDING/RUNNING/COMPLETED/FAILED/ABORTED)
        """
        ...

    def mark_running(self, run_id: str) -> bool:
        """Atomically transition a PENDING/RUNNING run to RUNNING; return whether it matched.

        Terminal or missing runs return False and remain unchanged. Execution
        callers must check the outcome before contacting the engine. RUNNING
        remains eligible for queue recovery of an interrupted attempt.
        """
        ...

    def update_result(
        self,
        run_id: str,
        content_long: str,
        extra: dict[str, Any] | None,
    ) -> None:
        """更新成功结果

        Args:
            run_id: 运行ID
            content_long: Bot 回复内容（长文本）
            extra: 结果额外信息
        """
        ...

    def update_error(
        self,
        run_id: str,
        error: str,
        *,
        error_code: str | None = None,
    ) -> None:
        """Record a failure and its optional original code in one update.

        Only a trusted caller that has associated the code with this attempt
        may supply it. A nonblank UTF-8 string of at most 65,535 bytes is
        stored verbatim; missing or unrepresentable codes are stored as NULL.
        The existing status/text winner is unchanged.
        """
        ...

    def update_aborted(self, run_id: str, reason: str) -> None:
        """更新为已主动取消状态

        Args:
            run_id: 运行ID
            reason: 取消原因
        """
        ...

    def begin_abort(self, run_id: str, reason: str) -> None:
        """Mark ABORTED and atomically capture ownership for owner cancellation.

        Store prior result RUNNING as ``abort_requires_engine`` in result_extra.
        Terminal runs are unchanged. Engine-reported cancellation uses
        ``update_aborted`` instead, because it needs no engine notification.
        """
        ...

    def mark_abort_dispatched(self, run_id: str) -> None:
        """Mark an ABORTED run safe for owner cancellation after engine dispatch.

        Stores ``abort_dispatched=True`` in result_extra, preserving its session.
        This records dispatch completion (including best-effort failure), not
        confirmation that the engine stopped. Non-ABORTED runs are unchanged.
        """
        ...

    def update_timeout(self, run_id: str, error: str) -> None:
        """更新超时信息（标记为 TIME_OUT 状态）

        Args:
            run_id: 运行ID
            error: 超时错误信息
        """
        ...

    def update_rate_limit(
        self,
        run_id: str,
        error: str,
        *,
        error_code: str | None = None,
    ) -> None:
        """更新限流终态（标记为 RATE_LIMIT 状态）。

        幂等：仅当记录处于 PENDING / RUNNING 时生效；已终态时 no-op。
        """
        ...

    def update_session_id(self, run_id: str, session_id: str) -> None:
        """更新运行记录的会话 ID

        在 DB-first 流程中，insert_run 在 create_session 之前执行，
        此方法用于在 create_session 成功后补写 session_id。
        将 session_id 合并到 result_extra JSON 中，不覆盖已有字段。

        Args:
            run_id: 运行ID
            session_id: 会话 ID
        """
        ...
