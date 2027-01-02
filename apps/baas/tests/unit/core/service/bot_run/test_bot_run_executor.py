"""QueueTaskMessageDispatcher + BotRunRequestExecutor 单元测试（增量 5；双表）。

QueueTaskMessageDispatcher 双写 baas_bot_run（结果）+ baas_bot_run_queue（工作项）；
BotRunRequestExecutor 入参是队列工作项，按 run_id 读 baas_bot_run 执行并写结果。
"""

from __future__ import annotations

import asyncio
import json
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.api.bcn import Attachment
from secbaas.community.api.bot_runtime import (
    BotBindingInfo,
    BotChatContext,
    BotChatExecutionError,
    BotResponse,
    BotServiceError,
)
from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.api.sse import StreamChunk
from secbaas.community.core.repository.api_gateway import APIKeyRecord
from secbaas.community.core.repository.bot_run import BotRunRecord
from secbaas.community.core.repository.bot_run_queue import BotRunQueueRecord
from secbaas.community.core.service.bot_run import BotBindingResolver
from secbaas.community.core.service.bot_run._bot_run_utils import (
    CALLER_SANDBOX_META_KEY,
)
from secbaas.community.core.service.bot_run._chat_failure import (
    BOT_RUN_ABORTED_ERROR_CODE,
)
from secbaas.community.core.service.bot_run._executor import (
    BotRunRequestExecutor,
    _rebuild_context,
)
from secbaas.community.spi.bot_service import BotBindingData


def _binding(**overrides) -> BotBindingInfo:
    defaults = dict(
        bot_id="b1",
        entity_id="e1",
        sandbox_id=None,
        device_id="dev-1",
        device_provider="baas",
        binding_id=1,
        device_props={},
        bot_type="personal",
        engine_type="openclaw",
    )
    defaults.update(overrides)
    return BotBindingInfo(**defaults)


def _binding_data(**overrides) -> BotBindingData:
    """Create BotBindingData for mocking get_binding()."""
    defaults = dict(
        bot_id="b1",
        owner_id="e1",
        bot_type="personal",
        engine_type="openclaw",
        binding_id=1,
        device_provider="baas",
        device_id="dev-1",
    )
    defaults.update(overrides)
    return BotBindingData(**defaults)


def _run(
    *, run_id: str, bot_id: str, metadata: dict | None, message_long: str = "msg"
) -> BotRunRecord:
    return BotRunRecord(
        id=1,
        gmt_create=None,
        gmt_modified=None,
        run_id=run_id,
        bot_id=bot_id,
        api_key_prefix="sk-",
        message="",
        message_long=message_long,
        metadata=metadata,
        status="PENDING",
        result_content="",
        result_content_long="",
        result_extra=None,
        error=None,
        completed_at=None,
    )


def _api_key_repo(prefix: str = "sk-") -> MagicMock:
    repo = MagicMock()
    repo.get_by_prefix.return_value = APIKeyRecord(
        id=1,
        gmt_create=None,
        gmt_modified=None,
        api_key_hash="hash",
        api_key_prefix=prefix,
        key_name=None,
        app_id="app-1",
        app_type="UNKNOWN",
        description=None,
        rate_limit_rpm=None,
        rate_limit_rpd=None,
        status="active",
        owner="test",
        tenant="",
        env="dev",
        creator="test",
        modifier=None,
        policy=None,
    )
    return repo


def _queue_rec(
    *,
    run_id: str,
    bot_id: str,
    session_id: str | None,
    meta: dict | None = None,
) -> BotRunQueueRecord:
    return BotRunQueueRecord(
        id=1,
        gmt_create=None,
        gmt_modified=None,
        run_id=run_id,
        bot_id=bot_id,
        session_id=session_id,
        status="RUNNING",
        assigned_worker="w",
        last_heartbeat=None,
        meta=meta or {},
    )


# ----------------------------- _rebuild_context -----------------------------


def test_rebuild_context_from_api_key():
    ctx = _rebuild_context("sk-abc", _api_key_repo("sk-abc"))
    assert ctx.api_key_prefix == "sk-abc"
    assert ctx.app_id == "app-1"
    assert ctx.app_type == "UNKNOWN"
    assert ctx.tenant == ""
    assert ctx.build_auth_token() == "OPEN_API:app:sk-abc"


def test_rebuild_context_from_metadata():
    """metadata 中有 app_id 时直接重建，不查 api_key_repository。"""
    repo = MagicMock()
    repo.get_by_prefix.side_effect = AssertionError("should not call get_by_prefix")
    ctx = _rebuild_context(
        "rk-prefix",
        repo,
        metadata={"app_id": "app-x", "app_type": "app", "tenant": "tn"},
    )
    assert ctx.api_key_prefix == "rk-prefix"
    assert ctx.app_id == "app-x"
    assert ctx.app_type == "app"
    assert ctx.tenant == "tn"
    assert ctx.build_auth_token() == "OPEN_API:app:rk-prefix"


def test_rebuild_context_metadata_without_app_id_falls_back():
    """metadata 中无 app_id 时 fallback 到 api_key_repository 反查。"""
    ctx = _rebuild_context(
        "sk-abc",
        _api_key_repo("sk-abc"),
        metadata={"request_type": "chat"},
    )
    assert ctx.api_key_prefix == "sk-abc"
    assert ctx.app_id == "app-1"


def test_rebuild_context_api_key_not_found():
    repo = MagicMock()
    repo.get_by_prefix.return_value = None
    with pytest.raises(ValueError, match="api key not found"):
        _rebuild_context("sk-gone", repo)


# ----------------------------- QueueTaskMessageDispatcher.dispatch_* (双写) -----------------------------


def _dispatcher_fresh(repo, queue):
    from secbaas.community.core.service.bot_run import QueueTaskMessageDispatcher

    return QueueTaskMessageDispatcher(
        run_repository=repo,
        queue_repository=queue,
        chunk_repository=MagicMock(),
        cache_plugin=MagicMock(),
    )


def test_dispatch_send_inserts_pending():
    repo, queue = MagicMock(), MagicMock()
    dispatcher = _dispatcher_fresh(repo, queue)
    ctx = BotChatContext(api_key_prefix="sk-", app_id="a", app_type="T", tenant="t")

    asyncio.run(
        dispatcher.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_binding(),
            context=ctx,
            bot_id="bot-1",
        )
    )

    # dispatch_send 只入队列工作项，不写结果行（由 BotRunner.deliver_message 写）
    repo.insert_run.assert_not_called()
    # 队列工作项
    q_kw = queue.insert_queue.call_args[1]
    assert q_kw["run_id"] == "run-1"
    assert q_kw["bot_id"] == "bot-1"
    assert q_kw["session_id"] == "sess-1"


def test_dispatch_send_no_session_id():
    repo, queue = MagicMock(), MagicMock()
    dispatcher = _dispatcher_fresh(repo, queue)
    ctx = BotChatContext(api_key_prefix="sk-", app_id="a", app_type="T")

    asyncio.run(
        dispatcher.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-2",
            session_id="",
            message="hello",
            binding_info=_binding(),
            context=ctx,
            bot_id="bot-1",
        )
    )
    repo.insert_run.assert_not_called()
    assert queue.insert_queue.call_args[1]["session_id"] == ""


def test_dispatch_inject_inserts_pending():
    repo, queue = MagicMock(), MagicMock()
    dispatcher = _dispatcher_fresh(repo, queue)
    ctx = BotChatContext(api_key_prefix="sk-", app_id="a", app_type="T")

    asyncio.run(
        dispatcher.dispatch_inject(
            bot_service=MagicMock(),
            run_id="run-3",
            session_id="sess-1",
            message="inject-msg",
            binding_info=_binding(),
            context=ctx,
            bot_id="bot-1",
        )
    )

    repo.insert_run.assert_not_called()
    q_kw = queue.insert_queue.call_args[1]
    assert q_kw["run_id"] == "run-3"
    assert q_kw["session_id"] == "sess-1"


# ----------------------------- BotRunRequestExecutor -----------------------------


async def test_executor_send_flow():
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r1",
        bot_id="bot-1:ent",
        metadata={
            "app_id": "a",
            "app_type": "T",
            "tenant": "t",
            "request_type": "chat",
        },
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.create_session = AsyncMock(return_value=MagicMock(session_id="sess-new"))
    bot_svc.send_message = AsyncMock(
        return_value=BotResponse(content="hello back", usage=None)
    )
    selector.select.return_value = bot_svc

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r1", bot_id="bot-1:ent", session_id="sess-1")
    )

    repo.mark_running.assert_called_once_with("r1")
    bot_svc.create_session.assert_not_awaited()
    bot_svc.send_message.assert_awaited_once()
    repo.update_result.assert_called_once()
    assert repo.update_result.call_args[1]["content_long"] == "hello back"


# ----------------------------- _do_send wait_result (ignore flags) -----------------------------


@pytest.mark.parametrize(
    "flag,value",
    [
        ("ignore_result", "true"),
        ("ignore_result", True),
        ("ignore_content", "true"),
        ("ignore_content", True),
    ],
)
async def test_executor_do_send_ignore_flags_wait_result_false(flag, value):
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-ignore",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", flag: value},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.send_message = AsyncMock(return_value=BotResponse(content="ok", usage=None))
    selector.select.return_value = bot_svc

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-ignore", bot_id="bot-1:ent", session_id="sess-1")
    )

    bot_svc.send_message.assert_awaited_once()
    assert bot_svc.send_message.call_args.kwargs["wait_result"] is False
    extra = repo.update_result.call_args[1]["extra"]
    assert extra["ignore_result"] == "true"


@pytest.mark.parametrize(
    "flag,value",
    [
        ("ignore_result", "false"),
        ("ignore_result", False),
        ("ignore_result", 0),
        ("ignore_content", "false"),
        ("ignore_content", False),
        ("ignore_content", 0),
    ],
)
async def test_executor_do_send_falsy_ignore_flags_wait_result_true(flag, value):
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-ignore",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", flag: value},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.send_message = AsyncMock(return_value=BotResponse(content="ok", usage=None))
    selector.select.return_value = bot_svc

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-ignore", bot_id="bot-1:ent", session_id="sess-1")
    )

    bot_svc.send_message.assert_awaited_once()
    assert bot_svc.send_message.call_args.kwargs["wait_result"] is True
    assert "ignore_result" not in repo.update_result.call_args[1]["extra"]


async def test_executor_do_send_ignore_content_takes_priority():
    """ignore_content 与 ignore_result 同时存在时，ignore_content 优先（与 runner 路径一致）。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-ignore",
        bot_id="bot-1:ent",
        metadata={
            "request_type": "chat",
            "ignore_result": False,
            "ignore_content": "true",
        },
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.send_message = AsyncMock(return_value=BotResponse(content="ok", usage=None))
    selector.select.return_value = bot_svc

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-ignore", bot_id="bot-1:ent", session_id="sess-1")
    )

    assert bot_svc.send_message.call_args.kwargs["wait_result"] is False


async def test_executor_caller_meta_sandbox_builds_caller_binding():
    """caller 模式：queue meta 带 sandbox 直接组 binding，不走正常解析。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-caller",
        bot_id="bot-1:ent",
        metadata={
            "app_id": "a",
            "app_type": "T",
            "tenant": "t",
            "request_type": "chat",
        },
    )
    plugin.get_binding = AsyncMock()
    plugin.get_caller_connection = AsyncMock()

    bot_svc = MagicMock()
    bot_svc.create_session = AsyncMock(return_value=MagicMock(session_id="sess-new"))
    bot_svc.send_message = AsyncMock(return_value=BotResponse(content="ok", usage=None))
    selector.select.return_value = bot_svc

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(
            run_id="r-caller",
            bot_id="bot-1:ent",
            session_id="sess-1",
            meta={
                CALLER_SANDBOX_META_KEY: "sbx-caller-9",
                "engine_type": "aicoding",
            },
        )
    )

    plugin.get_binding.assert_not_called()
    plugin.get_caller_connection.assert_not_called()
    selected = selector.select.call_args[0][0]
    assert selected.device_provider == "caller"
    assert selected.sandbox_id == "sbx-caller-9"
    assert selected.engine_type == "aicoding"
    bot_svc.send_message.assert_awaited_once()
    repo.mark_running.assert_called_once_with("r-caller")


async def test_executor_timeout_marks_timeout():
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-timeout",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.create_session = AsyncMock(return_value=MagicMock(session_id="sess-new"))
    bot_svc.send_message = AsyncMock(side_effect=TimeoutError())
    selector.select.return_value = bot_svc

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-timeout", bot_id="bot-1:ent", session_id="sess-1")
    )

    repo.update_timeout.assert_called_once()
    assert repo.update_timeout.call_args[0][0] == "r-timeout"
    repo.update_result.assert_not_called()


async def test_executor_send_persistence_failure_marks_failed_and_reraises():
    """S4: update_result 抛异常时 _do_send_persist 写 FAILED 终态（带具体消息）
    并 raise。execute() 的外层 except 会再次 mark_failed（idempotent）。
    关键是：业务进入 FAILED 终态 + 上层 worker 的 finally 路径能感知到处理结果。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-persist-fail",
        bot_id="bot-1:ent",
        metadata={
            "app_id": "a",
            "app_type": "T",
            "tenant": "t",
            "request_type": "chat",
        },
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.send_message = AsyncMock(
        return_value=BotResponse(content="hello back", usage=None)
    )
    selector.select.return_value = bot_svc

    # update_result 抛异常（如 OceanBase 1064），update_error 必须被调用为 FAILED 终态。
    repo.update_result.side_effect = RuntimeError("simulated 1064")

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )

    # execute() 的外层 except 会捕获并 mark FAILED，对调用方（worker）表现为正常返回。
    await executor.execute(
        _queue_rec(run_id="r-persist-fail", bot_id="bot-1:ent", session_id="sess-1")
    )

    # S4: update_result 被尝试一次
    repo.update_result.assert_called_once()
    # S4: update_error 被显式调用，消息包含 "result persistence failed"
    assert repo.update_error.called
    s4_call_msgs = [c[0][1] for c in repo.update_error.call_args_list if len(c[0]) >= 2]
    assert any("result persistence failed" in msg for msg in s4_call_msgs)
    assert any("simulated 1064" in msg for msg in s4_call_msgs)


async def test_executor_inject_flow():
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r2", bot_id="bot-1:ent", metadata={"request_type": "inject"}
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.create_session = AsyncMock()
    bot_svc.inject_message = AsyncMock()
    selector.select.return_value = bot_svc

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(
            run_id="r2",
            bot_id="bot-1:ent",
            session_id="sess-exist",
        )
    )

    bot_svc.create_session.assert_not_awaited()
    bot_svc.inject_message.assert_awaited_once()
    repo.update_result.assert_called_once()
    assert repo.update_result.call_args[1]["extra"]["injected"] == "true"


async def test_executor_binding_not_found():
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()
    repo.get_by_run_id.return_value = _run(run_id="r3", bot_id="bad-bot", metadata=None)
    plugin.get_binding = AsyncMock(
        side_effect=PaasError(ErrorCode.NOT_FOUND, "not found")
    )

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r3", bot_id="bad-bot", session_id="sess-3")
    )

    repo.update_error.assert_called_once()
    assert "binding not found" in repo.update_error.call_args[0][1]


async def test_executor_run_row_missing_is_noop():
    repo = MagicMock()
    plugin = MagicMock()
    repo.get_by_run_id.return_value = None
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    await executor.execute(_queue_rec(run_id="gone", bot_id="b", session_id="sess-x"))
    repo.update_error.assert_not_called()
    repo.update_result.assert_not_called()


# ----------------------------- BotRunRequestExecutor stream (agent merge) -----------------------------


async def _async_iter(chunks):
    for c in chunks:
        yield c


async def test_executor_stream_agent_merge():
    """stream 模式：agent 事件合并写 DB（JSON array），delta 合并写 DB。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="rs",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    chunks = [
        StreamChunk(
            type="agent",
            content="",
            metadata={"engine_frame": {"stream": "tool", "phase": "start"}},
        ),
        StreamChunk(
            type="agent",
            content="",
            metadata={"engine_frame": {"stream": "tool", "phase": "result"}},
        ),
        StreamChunk(type="delta", content="hel"),
        StreamChunk(type="delta", content="lo"),
        StreamChunk(type="final", content="hello world"),
    ]
    bot_svc = MagicMock()

    async def _stream_gen(*a, **kw):
        for c in chunks:
            yield c

    bot_svc.send_message_stream = _stream_gen
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="rs", bot_id="bot-1:ent", session_id="sess-s")
    )

    insert_calls = chunk_repo.insert_chunk.call_args_list

    # agent: 2 个 agent 事件合并为 1 行，content 是 JSON array
    agent_calls = [c for c in insert_calls if c[1]["chunk_type"] == "agent"]
    assert len(agent_calls) == 1
    agent_data = json.loads(agent_calls[0][1]["content"])
    assert len(agent_data) == 2
    assert agent_data[0]["engine_frame"]["phase"] == "start"
    assert agent_data[1]["engine_frame"]["phase"] == "result"

    # delta: 2 个 delta 合并为 1 行
    delta_calls = [c for c in insert_calls if c[1]["chunk_type"] == "delta"]
    assert len(delta_calls) == 1
    assert delta_calls[0][1]["content"] == "hello"

    # final: 1 行
    final_calls = [c for c in insert_calls if c[1]["chunk_type"] == "final"]
    assert len(final_calls) == 1
    assert final_calls[0][1]["content"] == "hello world"

    # seq 递增：按到达顺序 agent(1) → delta(2) → final(3)
    assert agent_calls[0][1]["seq"] == 1
    assert delta_calls[0][1]["seq"] == 2
    assert final_calls[0][1]["seq"] == 3

    # update_result 写入 final content
    repo.update_result.assert_called_once()
    assert repo.update_result.call_args[1]["content_long"] == "hello world"


async def test_executor_stream_error_flushes_agent_buffer():
    """stream 模式：异常时 flush agent buffer + 写 error chunk。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="re",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    async def _boom_stream(*a, **kw):
        raise RuntimeError("engine down")
        yield  # never reached, makes this an async generator

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _boom_stream
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="re", bot_id="bot-1:ent", session_id="sess-e")
    )

    # error chunk 写入
    error_calls = [
        c
        for c in chunk_repo.insert_chunk.call_args_list
        if c[1]["chunk_type"] == "error"
    ]
    assert len(error_calls) == 1
    assert error_calls[0][1]["content"] == "stream execution failed"

    repo.update_error.assert_called_once_with("re", "stream execution failed")


async def test_executor_stream_error_chunk_marks_failed():
    """stream 模式：error chunk 不再 fallthrough 为 COMPLETED，而是 update_error(FAILED)。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-err-chunk",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    chunks = [
        StreamChunk(type="delta", content="partial"),
        StreamChunk(type="error", content="CONNECTION_ERROR"),
    ]

    async def _stream_gen(*a, **kw):
        for c in chunks:
            yield c

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_gen
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-err-chunk", bot_id="bot-1:ent", session_id="sess-e")
    )

    # error chunk 应写入 DB
    error_calls = [
        c
        for c in chunk_repo.insert_chunk.call_args_list
        if c[1]["chunk_type"] == "error"
    ]
    assert len(error_calls) == 1
    assert error_calls[0][1]["content"] == "CONNECTION_ERROR"

    # bot_run 应标记为 FAILED，而非 COMPLETED
    repo.update_error.assert_called_once_with("r-err-chunk", "CONNECTION_ERROR")
    repo.update_result.assert_not_called()


async def test_executor_stream_command_timeout_marks_timeout(caplog):
    """stream 模式：底层 command 超时（``TimeoutError("Command timeout for ...")``）
    应与非流式路径对称落 ``TIME_OUT``，而非被通用异常兜底误记为 FAILED 流式失败。

    修复前 ``_do_send_stream`` 用 ``except Exception`` 吞掉 ``TimeoutError``，走
    ``persist_stream_exception`` 以 ERROR 级记 ``stream failed ...: command timeout``
    且终态为 FAILED；修复后透传到 ``execute()`` 的 ``except TimeoutError`` →
    ``update_timeout``，并以 WARNING 记录真实超时原因。
    """
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-stream-timeout",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    async def _timeout_stream(*a, **kw):
        raise TimeoutError("Command timeout for mng-xxx")
        yield  # pragma: no cover - makes this an async generator

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _timeout_stream
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )

    with caplog.at_level(logging.DEBUG):
        await executor.execute(
            _queue_rec(
                run_id="r-stream-timeout", bot_id="bot-1:ent", session_id="sess-to"
            )
        )

    # 终态落 TIME_OUT，而非 FAILED 流式失败
    repo.update_timeout.assert_called_once_with(
        "r-stream-timeout", "Task execution timeout"
    )
    repo.update_error.assert_not_called()
    repo.update_result.assert_not_called()

    # 不得再以 ERROR 级 "stream failed ...: command timeout" 上报超时
    error_lines = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR and "stream failed" in record.getMessage()
    ]
    assert not error_lines, caplog.text

    # 应以 WARNING 级记录真实超时原因（含 run_id 与底层超时消息），保留上下文
    warn_lines = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "r-stream-timeout" in record.getMessage()
        and "Command timeout" in record.getMessage()
    ]
    assert warn_lines, caplog.text


async def test_executor_stream_non_timeout_error_marks_failed_not_timeout():
    """stream 模式：非超时类异常（如 send_message_stream 透传的 BotServiceError）
    仍走 ``except Exception`` 落 FAILED，不应被 ``except TimeoutError`` 误判为
    TIME_OUT —— 与上一条超时用例共同构成 stream-service 传播与非超时错误边界。
    """
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-stream-error",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    async def _error_stream(*a, **kw):
        raise BotServiceError("engine connection reset")
        yield  # pragma: no cover - makes this an async generator

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _error_stream
    selector.select.return_value = bot_svc

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-stream-error", bot_id="bot-1:ent", session_id="sess-err")
    )

    # 非超时异常 → FAILED，而非 TIME_OUT
    repo.update_error.assert_called_once()
    repo.update_timeout.assert_not_called()
    repo.update_result.assert_not_called()


async def test_executor_stream_timeout_flush_failure_no_duplicate_chunks(caplog):
    """stream 超时：timeout 分支的 ``_flush_buffers`` 期内缓存写入失败属
    best-effort（仅 WARN），不应阻断流；stream 仍以 ``TimeoutError`` 透传到
    ``execute()`` 落 ``TIME_OUT``，且 delta 仅 ``insert_chunk`` 一次（不因外层
    二次 flush 重复写）。
    """
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-stream-timeout-flush-fail",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    async def _stream_then_timeout(*a, **kw):
        yield StreamChunk(type="delta", content="hi")
        raise TimeoutError("Command timeout for mng-xxx")

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_then_timeout
    selector.select.return_value = bot_svc

    cache_plugin = MagicMock()
    cache_plugin.set.side_effect = RuntimeError("cache write failed")
    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        cache_plugin,
        _api_key_repo(),
        MagicMock(),
        stream_flush_interval_seconds=10.0,
    )
    with caplog.at_level(logging.DEBUG):
        await executor.execute(
            _queue_rec(
                run_id="r-stream-timeout-flush-fail",
                bot_id="bot-1:ent",
                session_id="sess-tof",
            )
        )

    # delta 仅 insert 一次，未因外层二次 flush 重复写入
    delta_inserts = [
        c
        for c in chunk_repo.insert_chunk.call_args_list
        if c[1]["chunk_type"] == "delta"
    ]
    assert len(delta_inserts) == 1, chunk_repo.insert_chunk.call_args_list

    # 缓存写入失败 best-effort：流仍按超时透传落 TIME_OUT，而非 FAILED
    repo.update_timeout.assert_called_once()
    repo.update_error.assert_not_called()
    repo.update_result.assert_not_called()

    # 缓存写失败以 WARNING 记录（best-effort 证据），不抬到 ERROR
    warn_watermark = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and "watermark set failed" in r.getMessage()
    ]
    assert warn_watermark, caplog.text
    error_lines = [
        r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.ERROR and "stream failed" in r.getMessage()
    ]
    assert not error_lines, caplog.text


async def test_executor_stream_trailing_flush_cache_error_best_effort(caplog):
    """stream 正常结束的末尾 ``_flush_buffers`` 若缓存写抛超时/错误，已降级为
    best-effort（仅 WARN）：流仍成功落 ``update_result``，不被改写为 TIME_OUT 或
    FAILED；delta 仅 ``insert_chunk`` 一次。
    """
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-stream-trailing-flush-cache-err",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    async def _stream_only_delta(*a, **kw):
        yield StreamChunk(type="delta", content="hi")
        # 仅产出 delta 后结束，残留 pending 由末尾 flush 写出

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_only_delta
    selector.select.return_value = bot_svc

    cache_plugin = MagicMock()
    cache_plugin.set.side_effect = TimeoutError("cache set timeout")
    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        cache_plugin,
        _api_key_repo(),
        MagicMock(),
        stream_flush_interval_seconds=10.0,
    )
    with caplog.at_level(logging.DEBUG):
        await executor.execute(
            _queue_rec(
                run_id="r-stream-trailing-flush-cache-err",
                bot_id="bot-1:ent",
                session_id="sess-tft",
            )
        )

    delta_inserts = [
        c
        for c in chunk_repo.insert_chunk.call_args_list
        if c[1]["chunk_type"] == "delta"
    ]
    assert len(delta_inserts) == 1, chunk_repo.insert_chunk.call_args_list

    # 末尾 flush 缓存超时 best-effort：流仍成功，既非 TIME_OUT 也非 FAILED
    repo.update_result.assert_called_once()
    repo.update_timeout.assert_not_called()
    repo.update_error.assert_not_called()

    warn_watermark = [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and "watermark set failed" in r.getMessage()
    ]
    assert warn_watermark, caplog.text


async def test_executor_stream_trailing_flush_db_timeout_marks_failed(caplog):
    """stream 正常结束的末尾 ``_flush_buffers`` 的 DB 写若抛内置 ``TimeoutError``（如
    socket.timeout），不应被 ``execute()`` 的 ``except TimeoutError`` 误判为 TIME_OUT：
    末尾 flush 已用 ``try/except`` 包成 ``RuntimeError``，落到 ``except Exception`` 记为
    FAILED；delta 仅 ``insert_chunk`` 一次。
    """
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-stream-trailing-flush-db-to",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    async def _stream_delta_only(*a, **kw):
        yield StreamChunk(type="delta", content="hi")

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_delta_only
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    # 末尾 flush 写 delta 时 DB 抛内置 TimeoutError（缓存写是 best-effort，不会先抛）
    chunk_repo.insert_chunk.side_effect = TimeoutError("db write timeout")
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
        stream_flush_interval_seconds=10.0,
    )
    with caplog.at_level(logging.DEBUG):
        await executor.execute(
            _queue_rec(
                run_id="r-stream-trailing-flush-db-to",
                bot_id="bot-1:ent",
                session_id="sess-tft2",
            )
        )

    # 末尾 flush 的 DB 超时落 FAILED，而非 TIME_OUT；流未成功
    repo.update_error.assert_called()
    repo.update_timeout.assert_not_called()
    repo.update_result.assert_not_called()
    # delta insert 仅尝试一次（末尾 flush 失败即向上抛，不二次 flush）
    assert chunk_repo.insert_chunk.call_count == 1
    assert chunk_repo.insert_chunk.call_args[1]["chunk_type"] == "delta"


async def test_executor_stream_timeout_mid_flush_insert_failure_no_duplicate():
    """stream 命令超时分支的 ``_flush_buffers`` 期内若 DB ``insert_chunk`` 抛错（delta
    已成功落库、之后 agent 写失败），``stream_command_timeout`` 标志位使外层
    ``except Exception`` 直接 ``raise`` 而不再二次 flush，故 delta 仅 ``insert_chunk``
    一次（非重复写）；终态仍按命令超时落 ``TIME_OUT``，非 FAILED。
    """
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-stream-timeout-midflush-fail",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    async def _stream_delta_agent_then_timeout(*a, **kw):
        yield StreamChunk(type="delta", content="hi")
        yield StreamChunk(type="agent", metadata={"k": "v"})
        raise TimeoutError("Command timeout for mng-xxx")

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_delta_agent_then_timeout
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    # delta 写成功；紧随其后的 agent 写抛 TimeoutError
    chunk_repo.insert_chunk.side_effect = [
        None,
        TimeoutError("db agent insert timeout"),
    ]
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
        stream_flush_interval_seconds=10.0,
    )
    await executor.execute(
        _queue_rec(
            run_id="r-stream-timeout-midflush-fail",
            bot_id="bot-1:ent",
            session_id="sess-mf",
        )
    )

    # delta 仅落库一次；agent 写入失败但未触发二次 flush 重复写 delta
    delta_inserts = [
        c
        for c in chunk_repo.insert_chunk.call_args_list
        if c[1]["chunk_type"] == "delta"
    ]
    assert len(delta_inserts) == 1, chunk_repo.insert_chunk.call_args_list
    # 命令超时落 TIME_OUT，而非 FAILED
    repo.update_timeout.assert_called_once()
    repo.update_error.assert_not_called()
    repo.update_result.assert_not_called()


async def test_executor_stream_cancellation_propagates_uncaught(caplog):
    """stream 超时分类仅针对内置 ``TimeoutError``；调用方取消（``asyncio.CancelledError``，
    属 ``BaseException``）须原样透传，既不被 ``except TimeoutError`` 误记为 TIME_OUT，
    也不被 ``except Exception`` 吞成 ERROR 级 ``stream failed`` 的 FAILED 终态。

    这是 ``except TimeoutError`` 收窄后必须保持的取消语义边界（补齐缺乏的取消用例）。
    """
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-stream-cancel",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    async def _cancel_stream(*a, **kw):
        raise asyncio.CancelledError()
        yield  # pragma: no cover - makes this an async generator

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _cancel_stream
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(asyncio.CancelledError):
            await executor.execute(
                _queue_rec(
                    run_id="r-stream-cancel", bot_id="bot-1:ent", session_id="sess-cxl"
                )
            )

    # 取消原样透传：既不落 TIME_OUT，也不落 FAILED/结果
    repo.update_timeout.assert_not_called()
    repo.update_error.assert_not_called()
    repo.update_result.assert_not_called()
    chunk_repo.insert_chunk.assert_not_called()

    # 取消不被 except Exception 吞成 ERROR 级 stream failed 失败上报
    error_lines = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR and "stream failed" in record.getMessage()
    ]
    assert not error_lines, caplog.text


# ----------------------------- stream engine_type 透传 -----------------------------


async def test_executor_stream_engine_type_in_delta():
    """delta chunk 携带 engine_type 时，flush 写入 metadata JSON。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-et-d",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    chunks = [
        StreamChunk(type="delta", content="hi", engine_type="openclaw"),
        StreamChunk(type="final", content="done"),
    ]

    async def _stream_gen(*a, **kw):
        for c in chunks:
            yield c

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_gen
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-et-d", bot_id="bot-1:ent", session_id="sess-d")
    )

    delta_calls = [
        c
        for c in chunk_repo.insert_chunk.call_args_list
        if c[1]["chunk_type"] == "delta"
    ]
    assert len(delta_calls) == 1
    meta = json.loads(delta_calls[0][1]["metadata"])
    assert meta["engine_type"] == "openclaw"


async def test_executor_stream_engine_type_in_agent():
    """agent chunk 携带 engine_type 时，flush 写入 metadata JSON。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-et-a",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    chunks = [
        StreamChunk(
            type="agent",
            content="",
            metadata={"frame": 1},
            engine_type="dify",
        ),
        StreamChunk(type="final", content="done"),
    ]

    async def _stream_gen(*a, **kw):
        for c in chunks:
            yield c

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_gen
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-et-a", bot_id="bot-1:ent", session_id="sess-a")
    )

    agent_calls = [
        c
        for c in chunk_repo.insert_chunk.call_args_list
        if c[1]["chunk_type"] == "agent"
    ]
    assert len(agent_calls) == 1
    meta = json.loads(agent_calls[0][1]["metadata"])
    assert meta["engine_type"] == "dify"


async def test_executor_stream_engine_type_in_final_with_metadata():
    """final chunk 同时携带 metadata 和 engine_type 时，合并写入 metadata。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-et-f",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    chunks = [
        StreamChunk(
            type="final",
            content="result",
            metadata={"extra": "val"},
            engine_type="openclaw",
        ),
    ]

    async def _stream_gen(*a, **kw):
        for c in chunks:
            yield c

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_gen
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-et-f", bot_id="bot-1:ent", session_id="sess-f")
    )

    final_calls = [
        c
        for c in chunk_repo.insert_chunk.call_args_list
        if c[1]["chunk_type"] == "final"
    ]
    assert len(final_calls) == 1
    meta = json.loads(final_calls[0][1]["metadata"])
    assert meta["extra"] == "val"
    assert meta["engine_type"] == "openclaw"


async def test_executor_stream_engine_type_in_error_with_metadata():
    """error chunk 携带 metadata + engine_type 时，合并写入 metadata。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-et-e",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    chunks = [
        StreamChunk(
            type="error",
            content="boom",
            metadata={"code": 500},
            engine_type="dify",
        ),
    ]

    async def _stream_gen(*a, **kw):
        for c in chunks:
            yield c

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_gen
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-et-e", bot_id="bot-1:ent", session_id="sess-e")
    )

    error_calls = [
        c
        for c in chunk_repo.insert_chunk.call_args_list
        if c[1]["chunk_type"] == "error"
    ]
    assert len(error_calls) == 1
    meta = json.loads(error_calls[0][1]["metadata"])
    assert meta["code"] == 500
    assert meta["engine_type"] == "dify"


# ----------------------------- stream 字节阈值提前 flush（规避 ZDAS 1064） -----------------------------


async def test_executor_stream_agent_byte_threshold_splits_chunks():
    """stream 模式：agent buffer 累积字节 >= 阈值时提前 flush，拆为多条 agent chunk，
    每条 content 仍是合法 JSON array，回放侧按 seq 顺序 json.loads 拼接后等于原始事件。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-ag-thr",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    # 构造 N 个 agent 事件，使合并 content 字节超过阈值（默认 64KB）。
    # 每个 metadata 约 100B，N=800 -> ~80KB > 64KB，应触发至少一次字节阈值 flush。
    per_frame = {"engine_frame": {"stream": "tool", "phase": "x"}, "data": "x" * 80}
    n_frames = 800
    chunks = [
        StreamChunk(type="agent", content="", metadata=per_frame)
        for _ in range(n_frames)
    ]
    chunks.append(StreamChunk(type="final", content="done"))

    async def _stream_gen(*a, **kw):
        for c in chunks:
            yield c

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_gen
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
        stream_flush_max_content_bytes=4096,
    )
    await executor.execute(
        _queue_rec(run_id="r-ag-thr", bot_id="bot-1:ent", session_id="sess-a")
    )

    insert_calls = chunk_repo.insert_chunk.call_args_list
    agent_calls = [c for c in insert_calls if c[1]["chunk_type"] == "agent"]
    final_calls = [c for c in insert_calls if c[1]["chunk_type"] == "final"]

    # 字节阈值触发拆分：agent chunk 数 > 1
    assert len(agent_calls) > 1, "agent buffer should be split by byte threshold"
    # final 仍为 1 行
    assert len(final_calls) == 1

    # 每条 agent chunk content 仍是合法 JSON array
    all_frames = []
    for ac in agent_calls:
        frames = json.loads(ac[1]["content"])
        assert isinstance(frames, list)
        all_frames.extend(frames)

    # 按 seq 顺序拼接的帧等于原始事件集合
    assert len(all_frames) == n_frames

    # seq 严格递增
    seqs = [ac[1]["seq"] for ac in agent_calls] + [final_calls[0][1]["seq"]]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)


async def test_executor_stream_delta_byte_threshold_splits_chunks():
    """stream 模式：delta buffer 累积字节 >= 阈值时提前 flush，拆为多条 delta chunk。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-dl-thr",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    # 构造连续 delta 事件，累积字节超过阈值。
    piece = "x" * 1024
    n_pieces = 10  # 10KB > 4KB 阈值
    chunks = [StreamChunk(type="delta", content=piece) for _ in range(n_pieces)]
    chunks.append(StreamChunk(type="final", content="done"))

    async def _stream_gen(*a, **kw):
        for c in chunks:
            yield c

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_gen
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
        stream_flush_max_content_bytes=4096,
    )
    await executor.execute(
        _queue_rec(run_id="r-dl-thr", bot_id="bot-1:ent", session_id="sess-d")
    )

    insert_calls = chunk_repo.insert_chunk.call_args_list
    delta_calls = [c for c in insert_calls if c[1]["chunk_type"] == "delta"]
    final_calls = [c for c in insert_calls if c[1]["chunk_type"] == "final"]

    # 字节阈值触发拆分：delta chunk 数 > 1
    assert len(delta_calls) > 1, "delta buffer should be split by byte threshold"
    assert len(final_calls) == 1

    # 各 delta chunk content 拼接后等于原始 delta 内容
    merged = "".join(c[1]["content"] for c in delta_calls)
    assert merged == piece * n_pieces


async def test_executor_stream_byte_threshold_not_triggered_preserves_merge():
    """累积字节 < 阈值时不触发拆分，既有 agent/delta 合并语义不变。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-no-thr",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    chunks = [
        StreamChunk(
            type="agent",
            content="",
            metadata={"engine_frame": {"stream": "tool", "phase": "start"}},
        ),
        StreamChunk(
            type="agent",
            content="",
            metadata={"engine_frame": {"stream": "tool", "phase": "result"}},
        ),
        StreamChunk(type="delta", content="hel"),
        StreamChunk(type="delta", content="lo"),
        StreamChunk(type="final", content="hello world"),
    ]

    async def _stream_gen(*a, **kw):
        for c in chunks:
            yield c

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_gen
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    # 阈值足够大，这批小 payload 不会触发字节 flush
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
        stream_flush_max_content_bytes=1 << 20,
    )
    await executor.execute(
        _queue_rec(run_id="r-no-thr", bot_id="bot-1:ent", session_id="sess-n")
    )

    insert_calls = chunk_repo.insert_chunk.call_args_list
    agent_calls = [c for c in insert_calls if c[1]["chunk_type"] == "agent"]
    delta_calls = [c for c in insert_calls if c[1]["chunk_type"] == "delta"]
    final_calls = [c for c in insert_calls if c[1]["chunk_type"] == "final"]

    # 与既有 test_executor_stream_agent_merge 行为一致：不拆分
    assert len(agent_calls) == 1
    assert len(delta_calls) == 1
    assert len(final_calls) == 1
    agent_data = json.loads(agent_calls[0][1]["content"])
    assert len(agent_data) == 2
    assert delta_calls[0][1]["content"] == "hello"


# ----------------------------- 背压（队列深度 → 429） -----------------------------


def test_dispatch_send_backpressure_rejects():
    from secbaas.community.api.bot_runtime import TooManyRequestsError

    repo, queue = MagicMock(), MagicMock()
    repo.get_by_run_id.return_value = None
    queue.count_pending_by_bot.return_value = 100
    dispatcher = _dispatcher_with_depth(repo, queue, 100)
    ctx = BotChatContext(api_key_prefix="sk-", app_id="a", app_type="T")

    with pytest.raises(TooManyRequestsError):
        asyncio.run(
            dispatcher.dispatch_send(
                bot_service=MagicMock(),
                run_id="run-1",
                session_id="",
                message="hi",
                binding_info=_binding(),
                context=ctx,
                bot_id="bot-1",
            )
        )
    repo.insert_run.assert_not_called()
    queue.insert_queue.assert_not_called()


def test_dispatch_send_backpressure_allows_under_threshold():
    repo, queue = MagicMock(), MagicMock()
    repo.get_by_run_id.return_value = None
    queue.count_pending_by_bot.return_value = 99
    dispatcher = _dispatcher_with_depth(repo, queue, 100)
    ctx = BotChatContext(api_key_prefix="sk-", app_id="a", app_type="T")

    asyncio.run(
        dispatcher.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="",
            message="hi",
            binding_info=_binding(),
            context=ctx,
            bot_id="bot-1",
        )
    )
    repo.insert_run.assert_not_called()
    queue.insert_queue.assert_called_once()


def test_dispatch_disabled_backpressure_skips_count():
    repo, queue = MagicMock(), MagicMock()
    repo.get_by_run_id.return_value = None
    dispatcher = _dispatcher_with_depth(repo, queue, 0)  # 关闭
    ctx = BotChatContext(api_key_prefix="sk-", app_id="a", app_type="T")

    asyncio.run(
        dispatcher.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="",
            message="hi",
            binding_info=_binding(),
            context=ctx,
            bot_id="bot-1",
        )
    )
    queue.count_pending_by_bot.assert_not_called()
    queue.insert_queue.assert_called_once()


def _dispatcher_with_depth(repo, queue, depth):
    from secbaas.community.core.service.bot_run import QueueTaskMessageDispatcher

    return QueueTaskMessageDispatcher(
        run_repository=repo,
        queue_repository=queue,
        chunk_repository=MagicMock(),
        cache_plugin=MagicMock(),
        max_queue_depth=depth,
    )


# ----------------------------- _should_cleanup_chunks config tests -----------------------------


def _dispatcher_with_config(config_service=None):
    from secbaas.community.core.service.bot_run import QueueTaskMessageDispatcher

    return QueueTaskMessageDispatcher(
        run_repository=MagicMock(),
        queue_repository=MagicMock(),
        chunk_repository=MagicMock(),
        cache_plugin=MagicMock(),
        system_config_service=config_service,
    )


def _config_response(value: str | None):
    from datetime import datetime

    from secbaas.community.api.config_manage import SystemConfigResponse

    return SystemConfigResponse(
        id=1,
        conf_key="bot_run.chunk_cleanup_enabled",
        conf_value=value,
        env="dev",
        name="chunk_cleanup",
        description=None,
        creator="test",
        modifier="test",
        gmt_create=datetime.now(),
        gmt_modified=datetime.now(),
    )


class TestShouldCleanupChunks:
    def test_no_config_service_returns_true(self):
        """When system_config_service is None, cleanup is enabled by default."""
        dispatcher = _dispatcher_with_config(config_service=None)
        assert dispatcher._should_cleanup_chunks() is True

    def test_config_value_true_returns_true(self):
        """When conf_value is 'true', cleanup is enabled."""
        mock_service = MagicMock()
        mock_service.get_config.return_value = _config_response("true")
        dispatcher = _dispatcher_with_config(config_service=mock_service)
        assert dispatcher._should_cleanup_chunks() is True

    def test_config_value_false_returns_false(self):
        """When conf_value is 'false', cleanup is disabled."""
        mock_service = MagicMock()
        mock_service.get_config.return_value = _config_response("false")
        dispatcher = _dispatcher_with_config(config_service=mock_service)
        assert dispatcher._should_cleanup_chunks() is False

    def test_config_value_true_uppercase_returns_true(self):
        """When conf_value is 'TRUE' (case-insensitive), cleanup is enabled."""
        mock_service = MagicMock()
        mock_service.get_config.return_value = _config_response("TRUE")
        dispatcher = _dispatcher_with_config(config_service=mock_service)
        assert dispatcher._should_cleanup_chunks() is True

    def test_config_value_true_with_spaces_returns_true(self):
        """When conf_value has surrounding whitespace, cleanup is enabled."""
        mock_service = MagicMock()
        mock_service.get_config.return_value = _config_response("  true  ")
        dispatcher = _dispatcher_with_config(config_service=mock_service)
        assert dispatcher._should_cleanup_chunks() is True

    def test_config_none_returns_true(self):
        """When config record does not exist (None), cleanup is enabled by default."""
        mock_service = MagicMock()
        mock_service.get_config.return_value = None
        dispatcher = _dispatcher_with_config(config_service=mock_service)
        assert dispatcher._should_cleanup_chunks() is True

    def test_config_value_empty_returns_false(self):
        """When conf_value is empty string, cleanup is disabled."""
        mock_service = MagicMock()
        mock_service.get_config.return_value = _config_response("")
        dispatcher = _dispatcher_with_config(config_service=mock_service)
        assert dispatcher._should_cleanup_chunks() is False

    def test_config_value_none_returns_false(self):
        """When conf_value is None, cleanup is disabled."""
        mock_service = MagicMock()
        mock_service.get_config.return_value = _config_response(None)
        dispatcher = _dispatcher_with_config(config_service=mock_service)
        assert dispatcher._should_cleanup_chunks() is False

    def test_config_value_arbitrary_returns_false(self):
        """When conf_value is not 'true', cleanup is disabled."""
        mock_service = MagicMock()
        mock_service.get_config.return_value = _config_response("yes")
        dispatcher = _dispatcher_with_config(config_service=mock_service)
        assert dispatcher._should_cleanup_chunks() is False

    def test_config_read_exception_returns_true(self):
        """When get_config raises, cleanup is enabled by default (fail-open)."""
        mock_service = MagicMock()
        mock_service.get_config.side_effect = RuntimeError("db down")
        dispatcher = _dispatcher_with_config(config_service=mock_service)
        assert dispatcher._should_cleanup_chunks() is True


# ----------------------------- accepts -----------------------------


class TestAccepts:
    def test_accepts_returns_true(self):
        """QueueTaskMessageDispatcher.accepts always returns True."""
        dispatcher = _dispatcher_fresh(MagicMock(), MagicMock())
        assert dispatcher.accepts("any-bot-id") is True


# ----------------------------- _cleanup_chunks -----------------------------


class TestCleanupChunks:
    def test_should_cleanup_true_calls_delete(self):
        """When _should_cleanup_chunks is True, _cleanup_chunks deletes records."""
        from secbaas.community.core.service.bot_run import QueueTaskMessageDispatcher

        chunk_repo = MagicMock()
        dispatcher = QueueTaskMessageDispatcher(
            run_repository=MagicMock(),
            queue_repository=MagicMock(),
            chunk_repository=chunk_repo,
            cache_plugin=MagicMock(),
        )
        dispatcher._cleanup_chunks("run-1")
        chunk_repo.delete_chunks_by_run.assert_called_once_with("run-1")

    def test_cleanup_exception_is_swallowed(self):
        """_cleanup_chunks swallows exceptions from chunk_repository."""
        from secbaas.community.core.service.bot_run import QueueTaskMessageDispatcher

        chunk_repo = MagicMock()
        chunk_repo.delete_chunks_by_run.side_effect = RuntimeError("db error")
        dispatcher = QueueTaskMessageDispatcher(
            run_repository=MagicMock(),
            queue_repository=MagicMock(),
            chunk_repository=chunk_repo,
            cache_plugin=MagicMock(),
        )
        # should not raise
        dispatcher._cleanup_chunks("run-1")


# ----------------------------- Attachment reconstruction from meta (D-04 Step B) -----------------------------


async def test_executor_rebuilds_attachments_from_meta():
    """Worker reads attachments from queue record meta and rebuilds Attachment dataclass objects."""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r1",
        bot_id="bot-1:ent",
        metadata={
            "app_id": "a",
            "app_type": "T",
            "tenant": "t",
            "request_type": "chat",
        },
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.create_session = AsyncMock(return_value=MagicMock(session_id="sess-new"))
    bot_svc.send_message = AsyncMock(return_value=BotResponse(content="ok", usage=None))
    selector.select.return_value = bot_svc

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(
            run_id="r1",
            bot_id="bot-1:ent",
            session_id="sess-1",
            meta={
                "attachments": [
                    {
                        "attachment_id": "att_1",
                        "type": "image",
                        "file_name": "f1.png",
                        "url": "https://cdn.example.com/f1",
                    },
                    {
                        "attachment_id": "att_2",
                        "type": "image",
                        "file_name": "f2.png",
                        "url": "https://cdn.example.com/f2",
                    },
                ],
            },
        )
    )

    bot_svc.send_message.assert_awaited_once()
    call_kwargs = bot_svc.send_message.call_args.kwargs
    attachments = call_kwargs["attachments"]

    assert len(attachments) == 2
    # Verify rebuilt objects are domain Attachment dataclass instances
    assert isinstance(attachments[0], Attachment)
    assert attachments[0].attachment_id == "att_1"
    assert attachments[0].type == "image"
    assert attachments[0].file_name == "f1.png"
    assert attachments[0].url == "https://cdn.example.com/f1"

    assert isinstance(attachments[1], Attachment)
    assert attachments[1].attachment_id == "att_2"

    # Verify repo state updates still called
    repo.mark_running.assert_called_once_with("r1")
    repo.update_result.assert_called_once()


async def test_executor_handles_missing_attachments_in_meta():
    """Worker does not crash when queue record meta has no 'attachments' key."""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r1",
        bot_id="bot-1:ent",
        metadata={
            "app_id": "a",
            "app_type": "T",
            "tenant": "t",
            "request_type": "chat",
        },
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.create_session = AsyncMock(return_value=MagicMock(session_id="sess-new"))
    bot_svc.send_message = AsyncMock(return_value=BotResponse(content="ok", usage=None))
    selector.select.return_value = bot_svc

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r1", bot_id="bot-1:ent", session_id="sess-1")
    )

    bot_svc.send_message.assert_awaited_once()
    call_kwargs = bot_svc.send_message.call_args.kwargs
    # attachments should be None when meta has no attachments key
    assert call_kwargs["attachments"] is None

    # Verify repo state updates still called normally
    repo.mark_running.assert_called_once_with("r1")
    repo.update_result.assert_called_once()


# ----------------------------- eval_session_log 注入 -----------------------------


async def test_executor_eval_session_log_enriches_chat_metadata():
    """eval_session_log 非空时，build_chat_metadata 传入 eval_session_log，enrich_chat_metadata 被调用。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-eval",
        bot_id="bot-1:ent",
        metadata={
            "app_id": "a",
            "app_type": "T",
            "tenant": "t",
            "request_type": "chat",
            "eval_id": "eval-abc",
            "default_tag": "eval",
        },
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.send_message = AsyncMock(
        return_value=BotResponse(content="eval response", usage=None)
    )
    selector.select.return_value = bot_svc

    # 构造 mock eval_session_log
    eval_log = MagicMock()
    eval_log.enrich_chat_metadata.return_value = {
        "biz_task_id": "r-eval",
        "biz_scene": "eval:eval",
        "eval_observed": "true",
        "eval_run_id": "eval-abc",
    }

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        eval_session_log=eval_log,
    )
    await executor.execute(
        _queue_rec(run_id="r-eval", bot_id="bot-1:ent", session_id="sess-eval")
    )

    # enrich_chat_metadata 应被调用
    eval_log.enrich_chat_metadata.assert_called_once()

    # log_eval_session 应被调用
    eval_log.log_eval_session.assert_called_once_with(
        eval_id="eval-abc",
        bot_id="bot-1:ent",
        session_id="sess-eval",
        method="execute",
    )

    # chat_metadata 传入 send_message 应包含 eval 观测字段
    call_kwargs = bot_svc.send_message.call_args.kwargs
    assert call_kwargs["chat_metadata"]["eval_observed"] == "true"
    assert call_kwargs["chat_metadata"]["eval_run_id"] == "eval-abc"


async def test_executor_without_eval_id_does_not_write_eval_session_log():
    """The required eval plugin enriches metadata without recording a normal run."""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-no-eval",
        bot_id="bot-1:ent",
        metadata={
            "app_id": "a",
            "app_type": "T",
            "tenant": "t",
            "request_type": "chat",
        },
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    bot_svc = MagicMock()
    bot_svc.send_message = AsyncMock(
        return_value=BotResponse(content="normal response", usage=None)
    )
    selector.select.return_value = bot_svc
    eval_log = MagicMock()
    eval_log.enrich_chat_metadata.return_value = {
        "biz_task_id": "r-no-eval",
        "biz_scene": "default",
    }

    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        eval_session_log=eval_log,
    )
    await executor.execute(
        _queue_rec(run_id="r-no-eval", bot_id="bot-1:ent", session_id="sess-normal")
    )

    bot_svc.send_message.assert_awaited_once()
    eval_log.enrich_chat_metadata.assert_called_once()
    eval_log.log_eval_session.assert_not_called()


# ----------------------------- stream 定时 flush（上游 stall） -----------------------------


async def test_executor_stream_flushes_periodically_when_upstream_stalls():
    """上游 stall（长时间无新 chunk）时，buffer 按 flush 间隔定时 flush，
    而不是一直等下一个 chunk 才 flush。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-stall",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    # 第一个 delta 立即产出，随后上游 stall 远超 flush 间隔，最后才给 final。
    # 若 flush 依赖"下一个 chunk 到达"，则 delta 会被压到 final 才写出；
    # 定时 flush 应在 stall 期间就把 delta 写出去。
    flush_interval = 0.05
    stall_seconds = flush_interval * 6

    async def _stall_stream(*a, **kw):
        yield StreamChunk(type="delta", content="early")
        await asyncio.sleep(stall_seconds)
        yield StreamChunk(type="final", content="done")

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stall_stream
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    cache = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        cache,
        _api_key_repo(),
        MagicMock(),
        stream_flush_interval_seconds=flush_interval,
    )

    async def _run_exec():
        await executor.execute(
            _queue_rec(run_id="r-stall", bot_id="bot-1:ent", session_id="sess-stall")
        )

    task = asyncio.create_task(_run_exec())

    # 在 stall 期间轮询，delta 应在 final 到达前就被 flush 出去
    flushed_early = False
    for _ in range(int(stall_seconds / flush_interval)):
        await asyncio.sleep(flush_interval)
        delta_calls = [
            c
            for c in chunk_repo.insert_chunk.call_args_list
            if c[1]["chunk_type"] == "delta"
        ]
        if delta_calls:
            flushed_early = True
            break

    await task

    assert flushed_early, "delta should be flushed during stall, not wait for final"

    # 最终 delta + final 各一行，seq 递增
    insert_calls = chunk_repo.insert_chunk.call_args_list
    delta_calls = [c for c in insert_calls if c[1]["chunk_type"] == "delta"]
    final_calls = [c for c in insert_calls if c[1]["chunk_type"] == "final"]
    assert len(delta_calls) == 1
    assert delta_calls[0][1]["content"] == "early"
    assert len(final_calls) == 1
    assert delta_calls[0][1]["seq"] < final_calls[0][1]["seq"]

    # watermark 随 flush 推进
    assert cache.set.called
    repo.update_result.assert_called_once()


async def test_executor_stream_stall_then_normal_end_flushes_residual():
    """stall 后流正常结束（StopAsyncIteration），残留 buffer 被 flush，结果正常写入。"""
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-stall-end",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    flush_interval = 0.05

    async def _stall_then_end(*a, **kw):
        yield StreamChunk(type="delta", content="part1")
        await asyncio.sleep(flush_interval * 4)
        yield StreamChunk(type="delta", content="part2")
        yield StreamChunk(type="final", content="part1part2")

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stall_then_end
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
        stream_flush_interval_seconds=flush_interval,
    )
    await executor.execute(
        _queue_rec(run_id="r-stall-end", bot_id="bot-1:ent", session_id="sess-se")
    )

    insert_calls = chunk_repo.insert_chunk.call_args_list
    delta_calls = [c for c in insert_calls if c[1]["chunk_type"] == "delta"]
    final_calls = [c for c in insert_calls if c[1]["chunk_type"] == "final"]

    # stall 期间 part1 被定时 flush，part2 随后 flush：delta 拆为 2 行
    assert len(delta_calls) == 2
    assert delta_calls[0][1]["content"] == "part1"
    assert delta_calls[1][1]["content"] == "part2"
    assert len(final_calls) == 1

    # seq 严格递增
    seqs = [c[1]["seq"] for c in delta_calls] + [final_calls[0][1]["seq"]]
    assert seqs == sorted(seqs)

    # 结果正常写入 final content
    repo.update_result.assert_called_once()
    assert repo.update_result.call_args[1]["content_long"] == "part1part2"
    repo.update_error.assert_not_called()


async def test_executor_stream_interaction_and_error_chunks_written_inline():
    """stream 模式：interaction chunk 立即写入、error chunk 立即写入并标记 FAILED。

    覆盖 _handle_chunk 的 error / interaction 分支：两者都不进 buffer，
    直接 _write_chunk（先 flush 缓冲再写）。
    """
    repo = MagicMock()
    plugin = MagicMock()
    selector = MagicMock()

    repo.get_by_run_id.return_value = _run(
        run_id="r-int-err",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat", "stream": "true"},
    )
    plugin.get_binding = AsyncMock(return_value=_binding_data())

    chunks = [
        StreamChunk(type="interaction", content="tool-pick"),
        StreamChunk(type="delta", content="partial"),
        StreamChunk(type="error", content="CONNECTION_ERROR"),
    ]

    async def _stream_gen(*a, **kw):
        for c in chunks:
            yield c

    bot_svc = MagicMock()
    bot_svc.send_message_stream = _stream_gen
    selector.select.return_value = bot_svc

    chunk_repo = MagicMock()
    executor = BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        chunk_repo,
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )
    await executor.execute(
        _queue_rec(run_id="r-int-err", bot_id="bot-1:ent", session_id="sess-ie")
    )

    insert_calls = chunk_repo.insert_chunk.call_args_list
    interaction_calls = [c for c in insert_calls if c[1]["chunk_type"] == "interaction"]
    error_calls = [c for c in insert_calls if c[1]["chunk_type"] == "error"]
    delta_calls = [c for c in insert_calls if c[1]["chunk_type"] == "delta"]

    # interaction 立即写出一行
    assert len(interaction_calls) == 1
    assert interaction_calls[0][1]["content"] == "tool-pick"
    # error chunk 立即写出，不因 delta buffer 在 pending 而延迟
    assert len(error_calls) == 1
    assert error_calls[0][1]["content"] == "CONNECTION_ERROR"
    # error 前的 delta 也被 flush 成独立行
    assert len(delta_calls) == 1
    assert delta_calls[0][1]["content"] == "partial"

    # seq 递增且不重复
    seqs = [c[1]["seq"] for c in insert_calls]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)

    # 标记 FAILED，不写结果
    repo.update_error.assert_called_once_with("r-int-err", "CONNECTION_ERROR")
    repo.update_result.assert_not_called()


# ------------------- 调用方主动中止（BOT_RUN_ABORTED）的日志分级 -------------------


def _caller_abort_error() -> BotServiceError:
    """构造领域边界的引擎 aborted 终态异常。"""
    return BotChatExecutionError(
        "Failed to send message: aborted",
        chat_error_code=BOT_RUN_ABORTED_ERROR_CODE,
        aborted=True,
    )


def _engine_error_state_error(message: str) -> BotServiceError:
    """构造引擎 error 终态（无 chat_error_code）的对外形态：仍须按失败处理。"""
    return BotChatExecutionError(f"Failed to send message: {message}")


@pytest.mark.asyncio
async def test_executor_stream_exception_preserves_error_code_and_rate_limit():
    """queued-stream 异常经统一 persist_run_failure 保留 chat_error_code 与 RATE_LIMIT。"""
    from secbaas.community.api.bot_runtime import BotRateLimitError

    for exc, expected_method, expected_code in [
        (
            BotChatExecutionError(
                "Failed to send message: CHAT_EXECUTION_FAILED",
                chat_error_code="CHAT_EXECUTION_FAILED",
            ),
            "update_error",
            "CHAT_EXECUTION_FAILED",
        ),
        (
            BotRateLimitError(
                "too many active sessions",
                error_code="ACTIVE_SESSION_LIMIT_EXCEEDED",
            ),
            "update_rate_limit",
            "ACTIVE_SESSION_LIMIT_EXCEEDED",
        ),
    ]:
        repo = MagicMock()
        repo.mark_running.return_value = True
        repo.get_by_run_id.return_value = _run(
            run_id="r-stream-err",
            bot_id="bot-1",
            metadata={"stream": "true"},
            message_long="hi",
        )
        chunk_repo = MagicMock()
        cache = MagicMock()
        bot_svc = MagicMock()

        async def _raising_stream(*args, _exc=exc, **kwargs):
            raise _exc
            yield  # pragma: no cover

        bot_svc.send_message_stream = _raising_stream
        executor = BotRunRequestExecutor(
            run_repository=repo,
            binding_resolver=MagicMock(
                resolve_binding=AsyncMock(return_value=_binding())
            ),
            bot_service_selector=MagicMock(select=MagicMock(return_value=bot_svc)),
            chunk_repository=chunk_repo,
            cache_plugin=cache,
            api_key_repository=_api_key_repo(),
            eval_session_log=MagicMock(),
        )
        await executor.execute(
            _queue_rec(run_id="r-stream-err", bot_id="bot-1", session_id="s-1")
        )

        if expected_method == "update_error":
            repo.update_error.assert_called_once_with(
                "r-stream-err", "stream execution failed", error_code=expected_code
            )
        else:
            repo.update_rate_limit.assert_called_once_with(
                run_id="r-stream-err",
                error="too many active sessions",
                error_code=expected_code,
            )


def _make_send_executor(
    repo: MagicMock, send_side_effect: BaseException
) -> BotRunRequestExecutor:
    """按 timeout 用例同型构造 BotRunRequestExecutor；给 send_message 装异常。"""
    plugin = MagicMock()
    selector = MagicMock()
    plugin.get_binding = AsyncMock(return_value=_binding_data())
    bot_svc = MagicMock()
    bot_svc.create_session = AsyncMock(return_value=MagicMock(session_id="sess-new"))
    bot_svc.send_message = AsyncMock(side_effect=send_side_effect)
    selector.select.return_value = bot_svc
    return BotRunRequestExecutor(
        repo,
        BotBindingResolver(plugin),
        selector,
        MagicMock(),
        MagicMock(),
        _api_key_repo(),
        MagicMock(),
    )


async def test_executor_caller_abort_logged_info_not_error(caplog):
    """调用方主动中止是预期结果：ABORTED 终态保留，但不得再以 ERROR 记为失败。"""
    repo = MagicMock()
    repo.get_by_run_id.return_value = _run(
        run_id="r-abort",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat"},
    )
    executor = _make_send_executor(repo, _caller_abort_error())

    with caplog.at_level(logging.INFO):
        await executor.execute(
            _queue_rec(run_id="r-abort", bot_id="bot-1:ent", session_id="sess-abort")
        )

    error_lines = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
        and "[BotRunExecutor] failed" in record.getMessage()
    ]
    assert not error_lines, caplog.text
    infos = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.INFO
        and "[BotRunExecutor] run aborted by caller" in record.getMessage()
    ]
    assert infos, caplog.text
    assert "r-abort" in infos[0]
    repo.update_aborted.assert_called_once_with(
        "r-abort", "Failed to send message: aborted"
    )
    repo.update_error.assert_not_called()
    repo.update_result.assert_not_called()


async def test_executor_error_state_still_logs_error(caplog):
    """引擎 error 终态（无 ws_error_code）必须保持 ERROR 失败日志与 FAILED 终态。"""
    repo = MagicMock()
    repo.get_by_run_id.return_value = _run(
        run_id="r-err-state",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat"},
    )
    err = _engine_error_state_error(
        "session ended with error state: session_key=sess-err"
    )
    executor = _make_send_executor(repo, err)

    with caplog.at_level(logging.INFO):
        await executor.execute(
            _queue_rec(run_id="r-err-state", bot_id="bot-1:ent", session_id="sess-err")
        )

    error_lines = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
        and "[BotRunExecutor] failed" in record.getMessage()
    ]
    assert error_lines, caplog.text
    repo.update_error.assert_called_once_with(run_id="r-err-state", error=err.args[0])
    repo.update_aborted.assert_not_called()


async def test_executor_unexpected_failure_still_logs_error(caplog):
    """非 abort 的普通异常必须保持 ERROR 失败日志与 FAILED 终态（回归锚）。"""
    repo = MagicMock()
    repo.get_by_run_id.return_value = _run(
        run_id="r-boom",
        bot_id="bot-1:ent",
        metadata={"request_type": "chat"},
    )
    executor = _make_send_executor(repo, RuntimeError("boom"))

    with caplog.at_level(logging.INFO):
        await executor.execute(
            _queue_rec(run_id="r-boom", bot_id="bot-1:ent", session_id="sess-boom")
        )

    error_lines = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.ERROR
        and "[BotRunExecutor] failed" in record.getMessage()
    ]
    assert error_lines, caplog.text
    repo.update_error.assert_called_once_with(run_id="r-boom", error="boom")
    repo.update_aborted.assert_not_called()
