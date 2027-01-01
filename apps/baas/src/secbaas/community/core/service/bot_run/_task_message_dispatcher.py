"""TaskMessageDispatcher — asyncio.create_task 后台执行策略

从 BotRunner 提取的消息发送/注入执行逻辑，通过
asyncio.create_task 在后台 fire-and-forget 执行。

TaskConcurrencyPool 槽位在后台任务内部通过 acquire() 排队获取、
slot.run() / slot.release() 释放。

这是当前行为的直接提取，以便未来可以共存其他策略
（基于消息队列、线程池等）。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from secbaas.community.api.bot_runtime import BotBindingInfo, BotChatContext
from secbaas.community.api.sse import StreamChunk
from secbaas.community.core.repository.bot_run import (
    TERMINAL_STATUSES,
    BotRunRepository,
)
from secbaas.community.logger import get_logger

from ._chat_errors import exception_ws_error_code, is_rate_limit_error
from ._eval_env_headers import is_eval_stream
from ._run_outcome import StreamRunOutcomeTracker, record_run_failure
from ._stream_disconnect import (
    DirectStream,
    abort_stream,
    iter_with_abort_poll,
    log_stream_cancelled,
    should_abort_on_disconnect,
    until_aborted,
)

if TYPE_CHECKING:
    from secbaas.community.api.config_manage import SystemConfigManageService
    from secbaas.community.core.service.distributed_lock import DistributedLockService

    from ._task_concurrency_pool import TaskConcurrencyPool, TaskConcurrencySlot

logger = get_logger("core-bot-run")


class TaskMessageDispatcher:
    """使用 asyncio.create_task 的消息分发器实现

    当前策略：通过 asyncio.create_task 在 fire-and-forget 的后台任务中执行。
    TaskConcurrencyPool 槽位在任务内部通过 acquire() 排队获取。
    """

    def __init__(
        self,
        run_repository: BotRunRepository,
        task_pool: TaskConcurrencyPool | None = None,
        post_run_callback_factories: dict[str, Any] | None = None,
        lock_service: DistributedLockService | None = None,
        system_config_service: SystemConfigManageService | None = None,
    ):
        self._run_repository = run_repository
        self._task_pool = task_pool
        self._lock_service = lock_service
        self._system_config_service = system_config_service
        self._callback_factories = post_run_callback_factories or {}
        self._tasks: dict[str, asyncio.Future[None]] = {}

    def _track_task(self, run_id: str, task: asyncio.Future[None]) -> None:
        self._tasks[run_id] = task
        watcher = asyncio.create_task(self._watch_abort(run_id, task))

        def cleanup(done: asyncio.Future[None]) -> None:
            if self._tasks.get(run_id) is done:
                self._tasks.pop(run_id, None)
            watcher.cancel()

        task.add_done_callback(cleanup)

    async def _watch_abort(self, run_id: str, task: asyncio.Future[None]) -> None:
        # DB state is the cross-instance signal for the non-queue dispatcher.
        while not task.done():
            try:
                run = self._run_repository.get_by_run_id(run_id)
                if (
                    run is not None
                    and run.status == "ABORTED"
                    and (run.result_extra or {}).get("abort_dispatched")
                ):
                    task.cancel()
                    return
            except Exception:
                logger.warning("abort poll failed run_id=%s", run_id, exc_info=True)
            await asyncio.sleep(1)

    @property
    def order(self) -> int:
        return 0

    def accepts(self, bot_id: str) -> bool:
        """Default dispatcher accepts all bot_ids."""
        return True

    async def dispatch_send(
        self,
        *,
        bot_service: Any,
        run_id: str,
        session_id: str,
        message: str,
        binding_info: BotBindingInfo,
        context: BotChatContext | None = None,
        wait_result: bool = True,
        timeout: float,
        bot_id: str = "",
        callback: Any = None,
        chat_metadata: dict[str, str] | None = None,
        attachments: list[Any] | None = None,
        session_pending: bool = False,
        run_metadata: dict[str, Any] | None = None,
    ) -> None:
        task = asyncio.create_task(
            self._execute_send_message(
                bot_service=bot_service,
                run_id=run_id,
                session_id=session_id,
                message=message,
                binding_info=binding_info,
                context=context,
                wait_result=wait_result,
                timeout=timeout,
                bot_id=bot_id,
                chat_metadata=chat_metadata,
                attachments=attachments,
                session_pending=session_pending,
            )
        )
        self._track_task(run_id, task)
        task.add_done_callback(
            self._make_post_run_callback(callback, run_id)
            if callback is not None
            else self._handle_task_exception
        )

    async def dispatch_send_stream(
        self,
        *,
        bot_service: Any,
        run_id: str,
        session_id: str,
        message: str,
        binding_info: BotBindingInfo,
        context: BotChatContext | None = None,
        timeout: float,
        bot_id: str = "",
        chat_metadata: dict[str, str] | None = None,
        attachments: list[Any] | None = None,
        session_pending: bool = False,
        run_metadata: dict[str, Any] | None = None,
    ) -> AsyncIterator[StreamChunk]:
        """Direct streaming owns engine cancellation until the terminal frame.

        An explicit abort is noticed by polling the run row at a fixed cadence,
        whether the engine is streaming or silent.
        """
        if not self._run_repository.mark_running(run_id):
            return
        tracker = StreamRunOutcomeTracker()
        extra = {"session_id": session_id}
        abort_on_disconnect = should_abort_on_disconnect(
            self._system_config_service, binding_info.engine_type
        )
        signal: asyncio.Future[None] | None = None
        direct: DirectStream | None = None
        watched = None
        try:
            stream = bot_service.send_message_stream(
                session_id=session_id,
                message=message,
                binding_info=binding_info,
                context=context,
                timeout=timeout,
                chat_metadata=chat_metadata,
                attachments=attachments,
                session_pending=session_pending,
            )
            if is_eval_stream(binding_info, run_metadata, chat_metadata):
                signal = asyncio.get_running_loop().create_future()
                self._track_task(run_id, signal)
                stream = watched = until_aborted(stream, signal)
            if abort_on_disconnect:
                direct = self._build_direct_stream(
                    stream, bot_service, run_id, session_id, binding_info, context
                )
            source = direct if direct is not None else stream
            async for chunk in iter_with_abort_poll(
                source, self._run_repository, run_id
            ):
                tracker.observe(chunk)
                yield chunk
            tracker.finalize(self._run_repository, run_id, extra=extra)
        except (GeneratorExit, asyncio.CancelledError) as exc:
            await self._handle_stream_cancelled(
                run_id=run_id,
                session_id=session_id,
                exc=exc,
                direct=direct,
                tracker=tracker,
                extra=extra,
                abort_on_disconnect=abort_on_disconnect,
            )
            raise
        except Exception as e:
            record_run_failure(self._run_repository, run_id, e)
            yield StreamChunk(type="error", content=str(e))
        finally:
            await self._cleanup_stream_watchers(signal, watched)

    async def _cleanup_stream_watchers(
        self, signal: asyncio.Future[None] | None, watched: Any | None
    ) -> None:
        if signal is not None and not signal.done():
            signal.cancel()
        if watched is not None:
            await watched.aclose()

    def _build_direct_stream(
        self,
        stream: AsyncIterator[StreamChunk],
        bot_service: Any,
        run_id: str,
        session_id: str,
        binding_info: BotBindingInfo,
        context: BotChatContext | None,
    ) -> DirectStream:
        async def disconnect() -> None:
            await abort_stream(
                self._run_repository,
                self._lock_service,
                run_id,
                lambda: bot_service.abort(
                    session_id=session_id, binding_info=binding_info, context=context
                ),
            )

        return DirectStream(stream, disconnect)

    async def _handle_stream_cancelled(
        self,
        *,
        run_id: str,
        session_id: str,
        exc: BaseException,
        direct: DirectStream | None,
        tracker: StreamRunOutcomeTracker,
        extra: dict[str, Any],
        abort_on_disconnect: bool,
    ) -> None:
        log_stream_cancelled(
            run_id=run_id,
            session_id=session_id,
            exc=exc,
            direct=direct,
            chunk_count=tracker.chunk_count,
            tracker_terminal=tracker.terminal,
            abort_on_disconnect=abort_on_disconnect,
        )
        if not abort_on_disconnect:
            if tracker.terminal:
                tracker.finalize(self._run_repository, run_id, extra=extra)
            else:
                run = self._run_repository.get_by_run_id(run_id)
                if run is None or run.status not in TERMINAL_STATUSES:
                    self._run_repository.update_error(
                        run_id=run_id, error="stream interrupted"
                    )
            return
        if direct is not None and direct.terminal:
            tracker.finalize(self._run_repository, run_id, extra=extra)
        elif direct is None or (not direct.started and not direct.handled):
            # A waiting request does not own the session.
            self._run_repository.update_aborted(run_id, "stream interrupted")
        elif not direct.handled:
            await direct.disconnect()

    async def dispatch_inject(
        self,
        *,
        bot_service: Any,
        run_id: str,
        session_id: str,
        message: str,
        binding_info: BotBindingInfo,
        context: BotChatContext | None = None,
        bot_id: str = "",
        attachments: list[Any] | None = None,
        session_pending: bool = False,
        run_metadata: dict[str, Any] | None = None,
    ) -> None:
        task = asyncio.create_task(
            self._execute_inject_message(
                bot_service=bot_service,
                run_id=run_id,
                session_id=session_id,
                message=message,
                binding_info=binding_info,
                context=context,
                bot_id=bot_id,
                attachments=attachments,
                session_pending=session_pending,
            )
        )
        self._track_task(run_id, task)
        task.add_done_callback(self._handle_task_exception)

    # ── 私有方法 ──────────────────────────────────────────────────────────

    async def _acquire_slot(self, bot_id: str) -> TaskConcurrencySlot | None:
        """为后台任务获取并发槽位

        调用 acquire() 排队等待槽位。无 pool 时返回 None。
        """
        if self._task_pool is None:
            return None
        return await self._task_pool.acquire(key=bot_id)

    async def _execute_send_message(
        self,
        *,
        bot_service: Any,
        run_id: str,
        session_id: str,
        message: str,
        binding_info: BotBindingInfo,
        context: BotChatContext | None = None,
        wait_result: bool = True,
        timeout: float,
        bot_id: str = "",
        chat_metadata: dict[str, str] | None = None,
        attachments: list[Any] | None = None,
        session_pending: bool = False,
    ) -> None:
        """执行消息发送

        session_pending=True 时 session_id 为计划值，发送前由 bot_service 物化。
        """
        slot = await self._acquire_slot(bot_id)
        try:

            async def _do_send() -> None:
                # 1. 原子更新状态为 RUNNING（若已中止或终态则跳过执行）
                if not self._run_repository.mark_running(run_id):
                    return

                # 2. 发送消息
                response = await bot_service.send_message(
                    session_id=session_id,
                    message=message,
                    binding_info=binding_info,
                    wait_result=wait_result,
                    context=context,
                    timeout=max(timeout - 0.2, 0.1),
                    chat_metadata=chat_metadata,
                    attachments=attachments,
                    session_pending=session_pending,
                )

                # 3. 更新成功结果
                extra: dict[str, Any] = {"session_id": session_id}
                if not wait_result:
                    extra["ignore_result"] = "true"
                if response.usage:
                    extra["usage"] = {
                        "prompt_tokens": response.usage.get("prompt_tokens", 0),
                        "completion_tokens": response.usage.get("completion_tokens", 0),
                    }

                self._run_repository.update_result(
                    run_id=run_id,
                    content_long=response.content,
                    extra=extra,
                )

            if slot is not None:
                await slot.run(_do_send(), timeout=timeout)
            else:
                await _do_send()

        except TimeoutError:
            self._run_repository.update_timeout(
                run_id=run_id,
                error="Task execution timeout",
            )
            logger.warning("Send message timed out for run_id=%s", run_id)
        except Exception as e:
            record_run_failure(self._run_repository, run_id, e)
            # 调用方主动中止是预期结果：终态仍落 ABORTED，仅把日志降为正常流转。
            if exception_ws_error_code(e) == "BOT_RUN_ABORTED":
                logger.info("Run aborted by caller for run_id=%s: %s", run_id, e)
            elif is_rate_limit_error(e):
                # 限流是预期可重试终态（record_run_failure 已落 RATE_LIMIT）：降为
                # WARNING，避免被线上错误监控误报为运行失败噪音（与 BOT_RUN_ABORTED
                # 的降级同源；与 BotRunRequestExecutor 的 run rate-limited 同口径）。
                logger.warning("Run rate-limited for run_id=%s: %s", run_id, e)
            else:
                logger.exception("Send message failed for run_id=%s: %s", run_id, e)

    async def _execute_inject_message(
        self,
        *,
        bot_service: Any,
        run_id: str,
        session_id: str,
        message: str,
        binding_info: BotBindingInfo,
        context: BotChatContext | None = None,
        bot_id: str = "",
        attachments: list[Any] | None = None,
        session_pending: bool = False,
    ) -> None:
        """执行消息注入

        session_pending=True 时 session_id 为计划值，注入前由 bot_service 物化。
        """
        slot = await self._acquire_slot(bot_id)
        try:

            async def _do_inject() -> None:
                # 1. 原子更新状态为 RUNNING（若已中止或终态则跳过执行）
                if not self._run_repository.mark_running(run_id):
                    return

                # 2. 注入消息（不触发推理，无返回值）
                await bot_service.inject_message(
                    session_id=session_id,
                    message=message,
                    binding_info=binding_info,
                    context=context,
                    attachments=attachments,
                    session_pending=session_pending,
                )

                # 3. 更新成功结果（inject 无响应内容）
                self._run_repository.update_result(
                    run_id=run_id,
                    content_long="",
                    extra={"session_id": session_id, "injected": "true"},
                )

            if slot is not None:
                await slot.run(_do_inject())
            else:
                await _do_inject()

        except TimeoutError:
            self._run_repository.update_error(
                run_id=run_id,
                error="Task execution timeout",
            )
            logger.warning("Inject message timed out for run_id=%s", run_id)
        except Exception as e:
            record_run_failure(self._run_repository, run_id, e)
            # 调用方主动中止是预期结果：终态仍落 ABORTED，仅把日志降为正常流转。
            if exception_ws_error_code(e) == "BOT_RUN_ABORTED":
                logger.info("Run aborted by caller for run_id=%s: %s", run_id, e)
            elif is_rate_limit_error(e):
                # 限流是预期可重试终态（record_run_failure 已落 RATE_LIMIT）：降为
                # WARNING，避免被线上错误监控误报为运行失败噪音（同 BOT_RUN_ABORTED
                # 降级口径；与 send 路径及 BotRunRequestExecutor 保持一致）。
                logger.warning("Run rate-limited for run_id=%s: %s", run_id, e)
            else:
                logger.exception("Inject message failed for run_id=%s: %s", run_id, e)

    def _make_post_run_callback(self, callback: Any, run_id: str) -> Any:
        """构造 PostRunCallback 的 task done callback。

        callback 为字符串时视为注册名，从 DI 注入的 factories 查找实例并异步执行。
        """
        cb_name: str | None = callback if isinstance(callback, str) else None
        factories = self._callback_factories

        def _on_done(task: asyncio.Task[None]) -> None:
            if cb_name and run_id:
                cb_instance = factories.get(cb_name)
                if cb_instance is not None:
                    loop = asyncio.get_running_loop()
                    loop.create_task(cb_instance(run_id))
                else:
                    logger.warning(
                        "[task_dispatcher] callback %r not in factories",
                        cb_name,
                    )

        return _on_done

    def _handle_task_exception(self, task: asyncio.Task[None]) -> None:
        """处理后台任务的异常

        由 asyncio.Task.add_done_callback 调用，捕获并记录未处理异常。
        """
        if task.cancelled():
            return
        try:
            task.result()
        except Exception as e:
            logger.exception(f"Background task failed: {e}")
