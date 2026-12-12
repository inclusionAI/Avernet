"""入队 meta 的 lifecycle_stage 打标测试。

覆盖 AC-1：dispatch_send / dispatch_inject / dispatch_send_stream 都把
binding 解析出的阶段写入 queue meta 的 bot_options.lifecycle_stage；
draft/verify 独立，online/eval/all/未知统一落 online。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from secbaas.community.api.bot_runtime import BotBindingInfo
from secbaas.community.core.service.bot_run._queue_task_message_dispatcher import (
    QueueTaskMessageDispatcher,
)


def _make_dispatcher() -> QueueTaskMessageDispatcher:
    return QueueTaskMessageDispatcher(
        run_repository=MagicMock(),
        queue_repository=MagicMock(),
        chunk_repository=MagicMock(),
        cache_plugin=MagicMock(),
        max_queue_depth=0,
        system_config_service=None,
    )


def _binding(lifecycle_stage: str = "online") -> BotBindingInfo:
    return BotBindingInfo(
        bot_id="bot-1",
        entity_id="ent-1",
        sandbox_id="sb-1",
        device_id="dev-1",
        device_provider="docker",
        binding_id=1,
        engine_type="teclaw",
        lifecycle_stage=lifecycle_stage,
    )


def _stamped_stage(dispatcher: QueueTaskMessageDispatcher) -> str:
    meta = dispatcher._queue_repository.insert_queue.call_args.kwargs["meta"]
    return meta["bot_options"]["lifecycle_stage"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_stage", "expected"),
    [
        ("draft", "draft"),
        ("verify", "verify"),
        ("online", "online"),
        ("eval", "online"),
        ("all", "online"),
        ("unknown", "online"),
    ],
)
async def test_dispatch_send_stamps_normalized_stage(raw_stage, expected):
    dispatcher = _make_dispatcher()
    await dispatcher.dispatch_send(
        bot_service=MagicMock(),
        run_id="run-1",
        session_id="sess-1",
        message="hello",
        binding_info=_binding(raw_stage),
        bot_id="bot-1",
    )
    assert _stamped_stage(dispatcher) == expected


@pytest.mark.asyncio
async def test_dispatch_inject_stamps_draft_stage():
    dispatcher = _make_dispatcher()
    await dispatcher.dispatch_inject(
        bot_service=MagicMock(),
        run_id="run-1",
        session_id="sess-1",
        message="hello",
        binding_info=_binding("draft"),
        bot_id="bot-1",
    )
    assert _stamped_stage(dispatcher) == "draft"


@pytest.mark.asyncio
async def test_dispatch_send_stream_stamps_verify_stage():
    dispatcher = _make_dispatcher()

    async def _no_chunks(*_args, **_kwargs):
        if False:  # pragma: no cover - async generator with no items
            yield

    dispatcher._poll_chunks = _no_chunks  # type: ignore[method-assign]
    async for _ in dispatcher.dispatch_send_stream(
        bot_service=MagicMock(),
        run_id="run-1",
        session_id="sess-1",
        message="hello",
        binding_info=_binding("verify"),
        bot_id="bot-1",
    ):
        pass
    assert _stamped_stage(dispatcher) == "verify"


@pytest.mark.asyncio
async def test_default_binding_stage_is_online():
    dispatcher = _make_dispatcher()
    await dispatcher.dispatch_send(
        bot_service=MagicMock(),
        run_id="run-1",
        session_id="sess-1",
        message="hello",
        binding_info=BotBindingInfo(bot_id="bot-1", entity_id="ent-1"),
        bot_id="bot-1",
    )
    assert _stamped_stage(dispatcher) == "online"
