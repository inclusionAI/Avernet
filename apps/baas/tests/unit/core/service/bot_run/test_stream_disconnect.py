"""Direct SSE cancellation and durable state, using the real SQLite repository."""

import asyncio
import gc
import logging
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.api.sse import StreamChunk
from secbaas.community.api.sse._heartbeat import (
    convert_chunks_to_sse,
    with_sse_heartbeat,
)
from secbaas.community.core.service.bot_run._async_chat_client import AsyncChatClient
from secbaas.community.core.service.bot_run._baas_service import (
    BaasBotService,
    BaasBotServiceConfig,
)
from secbaas.community.core.service.bot_run._stream_disconnect import (
    should_abort_on_disconnect,
    until_aborted,
)
from secbaas.community.core.service.bot_run._task_message_dispatcher import (
    TaskMessageDispatcher,
)

from .test_worker import _mock_db_manager as _mock_db_manager
from .test_worker import db as db
from .test_worker import repo as repo


def _stream(
    repo,
    service,
    run_id="run",
    locks=None,
    system_config_service=None,
    engine_type="openclaw",
):
    repo.insert_run(
        run_id=run_id,
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="hello",
        metadata={"session_id": "shared"},
    )
    binding = MagicMock(engine_type=engine_type)
    return TaskMessageDispatcher(
        repo,
        lock_service=locks,
        system_config_service=system_config_service,
    ).dispatch_send_stream(
        bot_service=service,
        run_id=run_id,
        session_id="shared",
        message="hello",
        binding_info=binding,
        timeout=30,
    )


def _service(kind="delta"):
    async def send(**kwargs):
        yield StreamChunk(type=kind, content="text")
        if kind == "delta":
            await asyncio.Event().wait()

    return MagicMock(send_message_stream=send, abort=AsyncMock())


@pytest.mark.parametrize("fails", [False, True])
async def test_close_joins_abort_before_publishing_terminal(repo, fails, caplog):
    service = _service()
    started, release = asyncio.Event(), asyncio.Event()

    async def abort(**kwargs):
        started.set()
        await release.wait()
        if fails:
            raise RuntimeError("unavailable")

    service.abort.side_effect = abort
    stream = _stream(repo, service)
    with caplog.at_level(logging.INFO, logger="core-bot-run"):
        assert (await anext(stream)).type == "delta"
        closing = asyncio.create_task(stream.aclose())
        await asyncio.wait_for(started.wait(), 2)
        assert repo.get_by_run_id("run").status == "RUNNING"
        assert not closing.done()
        release.set()
        await asyncio.wait_for(closing, 2)
    service.abort.assert_awaited_once()
    run = repo.get_by_run_id("run")
    assert run.status == "ABORTED"
    assert run.result_extra["abort_dispatched"] is True
    infos = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.INFO
    ]
    assert any(
        "[TaskMessageDispatcher.dispatch_send_stream] stream cancelled: "
        "run_id=run session_id=shared reason=GeneratorExit "
        "started=True terminal=False handled=False chunks=1" in m
        for m in infos
    ), caplog.text
    assert any(
        f"[stream_disconnect.abort_stream] run_id=run abort_sent={not fails}" in m
        for m in infos
    ), caplog.text


async def test_until_aborted_consumer_close_does_not_yield_during_generator_exit():
    closed = asyncio.Event()

    async def source():
        try:
            yield StreamChunk(type="delta", content="text")
            await asyncio.Event().wait()
        finally:
            closed.set()

    signal = asyncio.get_running_loop().create_future()
    watched = until_aborted(source(), signal)

    assert (await anext(watched)).type == "delta"
    await watched.aclose()
    await asyncio.wait_for(closed.wait(), 2)


async def test_until_aborted_signal_close_yields_aborted_marker():
    async def source():
        yield StreamChunk(type="delta", content="text")
        await asyncio.Event().wait()

    signal = asyncio.get_running_loop().create_future()
    watched = until_aborted(source(), signal)

    assert (await anext(watched)).type == "delta"
    signal.cancel()
    assert (await anext(watched)).type == "aborted"
    await watched.aclose()


async def test_until_aborted_consumes_completed_read_exception_when_signal_wins():
    started = asyncio.Event()
    release = asyncio.Event()
    errors = []
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: errors.append(context))

    async def source():
        if False:
            yield StreamChunk(type="delta", content="never")
        started.set()
        await release.wait()
        raise RuntimeError("engine read failed")

    signal = loop.create_future()
    watched = until_aborted(source(), signal)
    reading = asyncio.create_task(anext(watched))
    try:
        await asyncio.wait_for(started.wait(), 2)
        signal.cancel()
        release.set()
        assert (await reading).type == "aborted"
        await watched.aclose()
        gc.collect()
        await asyncio.sleep(0)
        assert not any(
            "Task exception was never retrieved" in context.get("message", "")
            for context in errors
        )
    finally:
        loop.set_exception_handler(previous_handler)


@pytest.mark.parametrize("close", [True, False])
@pytest.mark.parametrize(
    "kind,status",
    [
        ("final", "COMPLETED"),
        ("error", "FAILED"),
        ("aborted", "ABORTED"),
        ("rate_limit", "RATE_LIMIT"),
    ],
)
async def test_terminal_frame_never_aborts(repo, kind, status, close):
    service = _service(kind)
    stream = _stream(repo, service)
    assert (await anext(stream)).type == kind
    if close:
        await stream.aclose()
    else:
        assert [chunk async for chunk in stream] == []
    service.abort.assert_not_awaited()
    assert repo.get_by_run_id("run").status == status


async def test_concurrent_terminal_wins(repo, caplog):
    service = _service()
    stream = _stream(repo, service)
    with caplog.at_level(logging.INFO, logger="core-bot-run"):
        await anext(stream)
        repo.update_timeout("run", "deadline")
        await stream.aclose()
    assert repo.get_by_run_id("run").status == "TIME_OUT"
    service.abort.assert_not_awaited()
    infos = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.INFO
    ]
    assert any(
        "[stream_disconnect.abort_stream] run_id=run abort_sent=False "
        "reason=not_running status=TIME_OUT" in m
        for m in infos
    ), caplog.text


async def test_heartbeat_disconnect_keeps_session_until_abort(repo):
    transport = MagicMock(is_connected=True)
    client = AsyncChatClient(transport=transport)
    entered, release = asyncio.Event(), asyncio.Event()

    async def send(**kwargs):
        client._sessions["shared"].stream_queue.put_nowait(
            StreamChunk(type="delta", content="hi")
        )
        return {"ok": True}

    async def abort(**kwargs):
        entered.set()
        await release.wait()

    transport.send = AsyncMock(side_effect=send)
    transport.abort = AsyncMock(side_effect=abort)
    service = BaasBotService(
        config=BaasBotServiceConfig(),
        client_pool=MagicMock(get=AsyncMock(return_value=client)),
        wss_resolver=MagicMock(
            dispatch_bot_ws_conn_info=AsyncMock(return_value=MagicMock())
        ),
        session_service=MagicMock(),
        engine_adapter_registry=MagicMock(),
        eval_consistency_check=MagicMock(),
    )
    converter = MagicMock()
    converter.convert.return_value.to_sse.return_value = "data"
    heartbeat = with_sse_heartbeat(
        convert_chunks_to_sse(_stream(repo, service), converter, "run")
    )
    assert await asyncio.wait_for(anext(heartbeat), 2) == "data"
    closing = asyncio.create_task(heartbeat.aclose())
    await asyncio.wait_for(entered.wait(), 2)
    assert "shared" in client._sessions
    rejected_chunks = [chunk async for chunk in _stream(repo, service, "rejected")]
    assert len(rejected_chunks) == 1
    assert rejected_chunks[0].type == "error"
    assert "Concurrent request on session shared" in rejected_chunks[0].content
    assert repo.get_by_run_id("rejected").status == "FAILED"
    release.set()
    await asyncio.wait_for(closing, 2)
    assert "shared" not in client._sessions
    transport.abort.assert_awaited_once_with(session_key="shared", run_id=None)
    assert repo.get_by_run_id("run").status == "ABORTED"
    transport.send.assert_awaited_once()

    async def recover(**kwargs):
        client._sessions["shared"].stream_queue.put_nowait(
            StreamChunk(type="final", content="recovered")
        )
        return {"ok": True}

    transport.send.side_effect = recover
    followup = _stream(repo, service, "next")
    assert [frame.content async for frame in followup] == ["recovered"]
    assert repo.get_by_run_id("next").status == "COMPLETED"
    transport.abort.assert_awaited_once()


async def test_repeated_cancel_joins_inflight_notification(repo):
    service = _service()
    started, release = asyncio.Event(), asyncio.Event()

    async def abort(**kwargs):
        started.set()
        await release.wait()

    service.abort.side_effect = abort
    stream = _stream(repo, service)
    await anext(stream)
    reading = asyncio.create_task(anext(stream))
    await asyncio.sleep(0)
    reading.cancel()
    await asyncio.wait_for(started.wait(), 2)
    reading.cancel()
    await asyncio.sleep(0)
    assert not reading.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(reading, 2)
    service.abort.assert_awaited_once()
    assert repo.get_by_run_id("run").status == "ABORTED"


async def test_explicit_abort_owns_notification(repo):
    service = _service()
    contended = asyncio.Event()

    @contextmanager
    def try_lock(lock_name, **kwargs):
        assert lock_name == "bot-run-abort:run"
        acquired = contended.is_set()
        contended.set()
        yield SimpleNamespace(acquired=acquired)

    stream = _stream(repo, service, locks=SimpleNamespace(try_lock=try_lock))
    await anext(stream)
    closing = asyncio.create_task(stream.aclose())
    await asyncio.wait_for(contended.wait(), 2)
    assert not closing.done()
    repo.begin_abort("run", "explicit abort")
    repo.mark_abort_dispatched("run")
    await asyncio.wait_for(closing, 2)
    service.abort.assert_not_awaited()
    assert repo.get_by_run_id("run").error == "explicit abort"


async def test_service_failure_then_close_does_not_abort(repo):
    async def fail(**kwargs):
        yield StreamChunk(type="delta", content="partial")
        raise RuntimeError("stream failed")

    service = MagicMock(send_message_stream=fail, abort=AsyncMock())
    stream = _stream(repo, service)
    await anext(stream)
    assert (await anext(stream)).type == "error"
    await stream.aclose()
    assert repo.get_by_run_id("run").status == "FAILED"
    service.abort.assert_not_awaited()


async def test_cancel_after_send_before_first_frame(repo, caplog):
    sent = asyncio.Event()
    transport = MagicMock(is_connected=True)

    async def send(**kwargs):
        sent.set()
        return {"ok": True}

    transport.send = AsyncMock(side_effect=send)
    client = AsyncChatClient(transport=transport)
    service = MagicMock(abort=AsyncMock())
    service.send_message_stream = lambda **kwargs: client.send_message_stream(
        "hi", session_key="shared"
    )
    with caplog.at_level(logging.INFO, logger="core-bot-run"):
        reading = asyncio.create_task(anext(_stream(repo, service)))
        await asyncio.wait_for(sent.wait(), 2)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
    service.abort.assert_awaited_once()
    assert repo.get_by_run_id("run").status == "ABORTED"
    assert "shared" not in client._sessions
    infos = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.INFO
    ]
    assert any(
        "[TaskMessageDispatcher.dispatch_send_stream] stream cancelled: "
        "run_id=run session_id=shared reason=CancelledError "
        "started=False terminal=False handled=True chunks=0" in m
        for m in infos
    ), caplog.text
    assert any(
        "[stream_disconnect.abort_stream] run_id=run abort_sent=True" in m
        for m in infos
    ), caplog.text


def _fake_config_service(values: dict[str, str | Exception]):
    def _get(key: str):
        val = values.get(key)
        if isinstance(val, Exception):
            raise val
        if val is None:
            return None
        return SimpleNamespace(conf_value=val)

    return SimpleNamespace(get_config=_get)


def test_should_abort_on_disconnect_config_resolution():
    assert should_abort_on_disconnect(None, "openclaw") is True

    cfg = _fake_config_service(
        {
            "bot_run.stream_disconnect_abort_enabled.openclaw": "false",
            "bot_run.stream_disconnect_abort_enabled.default": "true",
        }
    )
    assert should_abort_on_disconnect(cfg, "openclaw") is False
    assert should_abort_on_disconnect(cfg, "teclaw") is True

    cfg_default_off = _fake_config_service(
        {
            "bot_run.stream_disconnect_abort_enabled.teclaw": "TRUE",
            "bot_run.stream_disconnect_abort_enabled.default": "False",
        }
    )
    assert should_abort_on_disconnect(cfg_default_off, "openclaw") is False
    assert should_abort_on_disconnect(cfg_default_off, "teclaw") is True
    assert should_abort_on_disconnect(cfg_default_off, None) is False

    cfg_fallback = _fake_config_service(
        {
            "bot_run.stream_disconnect_abort_enabled.openclaw": RuntimeError("db down"),
            "bot_run.stream_disconnect_abort_enabled.hermes": "invalid",
            "bot_run.stream_disconnect_abort_enabled.default": "false",
        }
    )
    assert should_abort_on_disconnect(cfg_fallback, "openclaw") is False
    assert should_abort_on_disconnect(cfg_fallback, "hermes") is False


async def test_disconnect_abort_disabled_skips_abort_and_marks_failed(repo, caplog):
    cfg = _fake_config_service(
        {"bot_run.stream_disconnect_abort_enabled.openclaw": "false"}
    )
    service = _service()
    stream = _stream(
        repo,
        service,
        run_id="run-disabled",
        system_config_service=cfg,
        engine_type="openclaw",
    )
    with caplog.at_level(logging.INFO, logger="core-bot-run"):
        assert (await anext(stream)).type == "delta"
        await stream.aclose()

    service.abort.assert_not_awaited()
    run = repo.get_by_run_id("run-disabled")
    assert run.status == "FAILED"
    assert run.error == "stream interrupted"
    assert not (run.result_extra or {}).get("abort_dispatched")
    infos = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.INFO
    ]
    assert any(
        "[TaskMessageDispatcher.dispatch_send_stream] stream cancelled: "
        "run_id=run-disabled session_id=shared reason=GeneratorExit "
        "started=True terminal=False handled=False chunks=1 abort_enabled=False" in m
        for m in infos
    ), caplog.text


async def test_disconnect_abort_disabled_skips_inline_heartbeat_abort(repo, caplog):
    cfg = _fake_config_service(
        {"bot_run.stream_disconnect_abort_enabled.openclaw": "false"}
    )
    transport = MagicMock(is_connected=True)
    client = AsyncChatClient(transport=transport)

    async def send(**kwargs):
        client._sessions["shared"].stream_queue.put_nowait(
            StreamChunk(type="delta", content="hi")
        )
        return {"ok": True}

    transport.send = AsyncMock(side_effect=send)
    transport.abort = AsyncMock()
    service = BaasBotService(
        config=BaasBotServiceConfig(),
        client_pool=MagicMock(get=AsyncMock(return_value=client)),
        wss_resolver=MagicMock(
            dispatch_bot_ws_conn_info=AsyncMock(return_value=MagicMock())
        ),
        session_service=MagicMock(),
        engine_adapter_registry=MagicMock(),
        eval_consistency_check=MagicMock(),
    )
    converter = MagicMock()
    converter.convert.return_value.to_sse.return_value = "data"
    heartbeat = with_sse_heartbeat(
        convert_chunks_to_sse(
            _stream(
                repo,
                service,
                run_id="run-hb-off",
                system_config_service=cfg,
                engine_type="openclaw",
            ),
            converter,
            "run-hb-off",
        )
    )
    with caplog.at_level(logging.INFO, logger="core-bot-run"):
        assert await asyncio.wait_for(anext(heartbeat), 2) == "data"
        await asyncio.wait_for(heartbeat.aclose(), 2)

    transport.abort.assert_not_awaited()
    run = repo.get_by_run_id("run-hb-off")
    assert run.status == "FAILED"
    assert run.error == "stream interrupted"
    infos = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.INFO
    ]
    assert any(
        "run_id=run-hb-off session_id=shared reason=CancelledError "
        "started=True terminal=False handled=False chunks=1 abort_enabled=False" in m
        for m in infos
    ), caplog.text


async def test_disconnect_abort_disabled_preserves_terminal_and_concurrent_timeout(
    repo,
):
    cfg = _fake_config_service(
        {"bot_run.stream_disconnect_abort_enabled.openclaw": "false"}
    )
    # 1. Terminal frame delivered before immediate close stays COMPLETED
    final_service = _service("final")
    final_stream = _stream(
        repo,
        final_service,
        run_id="run-final-off",
        system_config_service=cfg,
        engine_type="openclaw",
    )
    assert (await anext(final_stream)).type == "final"
    await final_stream.aclose()
    assert repo.get_by_run_id("run-final-off").status == "COMPLETED"
    final_service.abort.assert_not_awaited()

    # 2. Concurrent TIME_OUT before close is not overwritten by FAILED
    delta_service = _service("delta")
    delta_stream = _stream(
        repo,
        delta_service,
        run_id="run-timeout-off",
        system_config_service=cfg,
        engine_type="openclaw",
    )
    await anext(delta_stream)
    repo.update_timeout("run-timeout-off", "deadline")
    await delta_stream.aclose()
    assert repo.get_by_run_id("run-timeout-off").status == "TIME_OUT"
    delta_service.abort.assert_not_awaited()

    # 3. Other engine not disabled still aborts as before
    other_service = _service("delta")
    other_stream = _stream(
        repo,
        other_service,
        run_id="run-teclaw-on",
        system_config_service=cfg,
        engine_type="teclaw",
    )
    await anext(other_stream)
    await other_stream.aclose()
    other_service.abort.assert_awaited_once()
    assert repo.get_by_run_id("run-teclaw-on").status == "ABORTED"
