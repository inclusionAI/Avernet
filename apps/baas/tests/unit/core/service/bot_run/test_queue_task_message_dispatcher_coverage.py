import json
from unittest.mock import MagicMock, patch

import pytest

from secbaas.community.api.bcn import Attachment
from secbaas.community.api.bot_runtime import (
    BotBindingInfo,
    BotChatContext,
    TooManyRequestsError,
)
from secbaas.community.api.sse import StreamChunk
from secbaas.community.core.service.bot_run._queue_task_message_dispatcher import (
    QueueTaskMessageDispatcher,
)


def _make_dispatcher(**overrides):
    defaults = dict(
        run_repository=MagicMock(),
        queue_repository=MagicMock(),
        chunk_repository=MagicMock(),
        cache_plugin=MagicMock(),
        max_queue_depth=0,
        system_config_service=None,
    )
    defaults.update(overrides)
    return QueueTaskMessageDispatcher(**defaults)


def _make_binding_info(engine_type: str = "openclaw"):
    return BotBindingInfo(
        bot_id="bot-1",
        entity_id="ent-1",
        sandbox_id="sb-1",
        device_id="dev-1",
        device_provider="docker",
        binding_id=1,
        engine_type=engine_type,
    )


class TestProperties:
    def test_order(self):
        d = _make_dispatcher()
        assert d.order == 100

    def test_accepts(self):
        d = _make_dispatcher()
        assert d.accepts("any-bot") is True


class TestDispatchSend:
    @pytest.mark.asyncio
    async def test_basic_send(self):
        d = _make_dispatcher()
        await d.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        )
        d._queue_repository.insert_queue.assert_called_once()
        call_kwargs = d._queue_repository.insert_queue.call_args.kwargs
        assert call_kwargs["run_id"] == "run-1"
        assert call_kwargs["bot_id"] == "bot-1"
        assert call_kwargs["meta"]["request_type"] == "chat"
        assert call_kwargs["meta"]["engine_type"] == "openclaw"

    @pytest.mark.asyncio
    async def test_send_stamps_teclaw_engine_type(self):
        d = _make_dispatcher()
        await d.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info("teclaw"),
            bot_id="bot-1",
        )
        meta = d._queue_repository.insert_queue.call_args.kwargs["meta"]
        assert meta["engine_type"] == "teclaw"

    @pytest.mark.asyncio
    async def test_send_with_callback_string(self):
        d = _make_dispatcher()
        await d.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
            callback="my_callback",
        )
        call_kwargs = d._queue_repository.insert_queue.call_args.kwargs
        assert call_kwargs["meta"]["callback_function"] == "my_callback"

    @pytest.mark.asyncio
    async def test_send_with_callback_non_string(self):
        d = _make_dispatcher()
        await d.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
            callback=MagicMock(),
        )
        call_kwargs = d._queue_repository.insert_queue.call_args.kwargs
        assert "callback_function" not in call_kwargs["meta"]

    @pytest.mark.asyncio
    async def test_send_with_timeout(self):
        d = _make_dispatcher()
        await d.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
            timeout=30,
        )
        call_kwargs = d._queue_repository.insert_queue.call_args.kwargs
        assert call_kwargs["meta"]["timeout"] == 30

    @pytest.mark.asyncio
    async def test_send_with_context(self):
        d = _make_dispatcher()
        ctx = BotChatContext(
            api_key_prefix="prefix", app_id="app-1", app_type="web", tenant="t-1"
        )
        await d.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            context=ctx,
            bot_id="bot-1",
        )
        d._queue_repository.insert_queue.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_backpressure_raises(self):
        d = _make_dispatcher(max_queue_depth=5)
        d._queue_repository.count_pending_by_bot.return_value = 5
        with pytest.raises(TooManyRequestsError):
            await d.dispatch_send(
                bot_service=MagicMock(),
                run_id="run-1",
                session_id="sess-1",
                message="hello",
                binding_info=_make_binding_info(),
                bot_id="bot-1",
            )

    @pytest.mark.asyncio
    async def test_send_backpressure_query_fails_does_not_raise(self):
        d = _make_dispatcher(max_queue_depth=5)
        d._queue_repository.count_pending_by_bot.side_effect = RuntimeError("db error")
        await d.dispatch_send(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        )
        d._queue_repository.insert_queue.assert_called_once()


class TestDispatchInject:
    @pytest.mark.asyncio
    async def test_basic_inject(self):
        d = _make_dispatcher()
        await d.dispatch_inject(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="inject",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        )
        d._queue_repository.insert_queue.assert_called_once()
        call_kwargs = d._queue_repository.insert_queue.call_args.kwargs
        assert call_kwargs["meta"]["request_type"] == "inject"
        # inject 无调用方 timeout，写默认值以便被 Worker 超时扫描收敛
        assert call_kwargs["meta"]["timeout"] == 300.0
        assert call_kwargs["meta"]["engine_type"] == "openclaw"

    @pytest.mark.asyncio
    async def test_inject_stamps_teclaw_engine_type(self):
        d = _make_dispatcher()
        await d.dispatch_inject(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="inject",
            binding_info=_make_binding_info("teclaw"),
            bot_id="bot-1",
        )
        meta = d._queue_repository.insert_queue.call_args.kwargs["meta"]
        assert meta["engine_type"] == "teclaw"

    @pytest.mark.asyncio
    async def test_inject_with_attachments(self):
        d = _make_dispatcher()
        att = Attachment(
            attachment_id="att_1",
            type="image",
            file_name="f.png",
            url="https://cdn.example.com/f",
        )
        await d.dispatch_inject(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="inject",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
            attachments=[att],
        )
        call_kwargs = d._queue_repository.insert_queue.call_args.kwargs
        assert "attachments" in call_kwargs["meta"]
        assert call_kwargs["meta"]["attachments"][0]["attachment_id"] == "att_1"

    @pytest.mark.asyncio
    async def test_inject_backpressure_raises(self):
        d = _make_dispatcher(max_queue_depth=3)
        d._queue_repository.count_pending_by_bot.return_value = 3
        with pytest.raises(TooManyRequestsError):
            await d.dispatch_inject(
                bot_service=MagicMock(),
                run_id="run-1",
                session_id="sess-1",
                message="inject",
                binding_info=_make_binding_info(),
                bot_id="bot-1",
            )


class TestDispatchSendStreamEngineType:
    """engine_type 从 chunk 表 metadata 还原到 StreamChunk 的测试。"""

    @pytest.mark.asyncio
    async def test_agent_chunk_with_engine_type(self):
        """agent chunk 的 metadata 含 engine_type 时，还原到 StreamChunk。"""
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:agent"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "agent"
        chunk_rec.content = json.dumps([{"frame": 1}])
        chunk_rec.metadata = json.dumps({"engine_type": "dify"})
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        agent_chunks = [c for c in chunks if c.type == "agent"]
        assert len(agent_chunks) == 1
        assert agent_chunks[0].engine_type == "dify"

    @pytest.mark.asyncio
    async def test_agent_chunk_engine_type_invalid_metadata_json(self):
        """agent chunk 的 metadata 非法 JSON 时，engine_type 为 None。"""
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:agent"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "agent"
        chunk_rec.content = json.dumps([{"frame": 1}])
        chunk_rec.metadata = "bad json"
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        agent_chunks = [c for c in chunks if c.type == "agent"]
        assert len(agent_chunks) == 1
        assert agent_chunks[0].engine_type is None

    @pytest.mark.asyncio
    async def test_non_agent_chunk_engine_type_only_metadata(self):
        """非 agent chunk 的 metadata 仅含 engine_type 时，pop 后 metadata 为 None。"""
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:final"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "final"
        chunk_rec.content = "done"
        chunk_rec.metadata = json.dumps({"engine_type": "openclaw"})
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        d._run_repository.get_by_run_id.return_value = None

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        assert len(chunks) == 1
        assert chunks[0].engine_type == "openclaw"
        assert chunks[0].metadata is None

    @pytest.mark.asyncio
    async def test_non_agent_chunk_engine_type_with_other_metadata(self):
        """非 agent chunk 的 metadata 同时含 engine_type 和其他字段时，保留剩余 metadata。"""
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:final"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "final"
        chunk_rec.content = "done"
        chunk_rec.metadata = json.dumps({"engine_type": "openclaw", "extra": "val"})
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        d._run_repository.get_by_run_id.return_value = None

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        assert len(chunks) == 1
        assert chunks[0].engine_type == "openclaw"
        assert chunks[0].metadata == {"extra": "val"}

    @pytest.mark.asyncio
    async def test_non_agent_chunk_engine_type_invalid_metadata_json(self):
        """非 agent chunk 的 metadata 非法 JSON 时，engine_type 为 None。"""
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:final"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "final"
        chunk_rec.content = "done"
        chunk_rec.metadata = "bad json"
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        d._run_repository.get_by_run_id.return_value = None

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        assert len(chunks) == 1
        assert chunks[0].engine_type is None
        assert chunks[0].metadata is None


class TestDispatchSendStream:
    @pytest.mark.asyncio
    async def test_stream_basic_with_final(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:final"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "final"
        chunk_rec.content = "done"
        chunk_rec.metadata = None
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        d._run_repository.get_by_run_id.return_value = None

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        assert len(chunks) == 1
        assert chunks[0].type == "final"

    @pytest.mark.asyncio
    async def test_stream_stamps_teclaw_engine_type(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:final"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "final"
        chunk_rec.content = "done"
        chunk_rec.metadata = None
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        d._run_repository.get_by_run_id.return_value = None

        async for _ in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info("teclaw"),
            bot_id="bot-1",
        ):
            pass

        meta = d._queue_repository.insert_queue.call_args.kwargs["meta"]
        assert meta["engine_type"] == "teclaw"

    @pytest.mark.asyncio
    async def test_stream_with_error_chunk(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:error"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "error"
        chunk_rec.content = "fail"
        chunk_rec.metadata = None
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        d._run_repository.get_by_run_id.return_value = None

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        assert len(chunks) == 1
        assert chunks[0].type == "error"

    @pytest.mark.asyncio
    async def test_stream_with_agent_chunk(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:agent"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "agent"
        chunk_rec.content = json.dumps([{"frame": 1}, {"frame": 2}])
        chunk_rec.metadata = None
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        agent_chunks = [c for c in chunks if c.type == "agent"]
        assert len(agent_chunks) == 2

    @pytest.mark.asyncio
    async def test_stream_with_agent_chunk_invalid_json(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:agent"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "agent"
        chunk_rec.content = "not json"
        chunk_rec.metadata = None
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        agent_chunks = [c for c in chunks if c.type == "agent"]
        assert len(agent_chunks) == 0

    @pytest.mark.asyncio
    async def test_stream_with_metadata_json(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:text"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "text"
        chunk_rec.content = "hello"
        chunk_rec.metadata = '{"key": "value"}'
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        text_chunks = [c for c in chunks if c.type == "text"]
        assert len(text_chunks) == 1
        assert text_chunks[0].metadata == {"key": "value"}

    @pytest.mark.asyncio
    async def test_stream_with_metadata_invalid_json(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "1:text"
        chunk_rec = MagicMock()
        chunk_rec.seq = 1
        chunk_rec.chunk_type = "text"
        chunk_rec.content = "hello"
        chunk_rec.metadata = "bad json"
        d._chunk_repository.get_chunks_after.return_value = [chunk_rec]
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        text_chunks = [c for c in chunks if c.type == "text"]
        assert len(text_chunks) == 1
        assert text_chunks[0].metadata is None

    @pytest.mark.asyncio
    async def test_stream_timeout_exceeded(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = None
        d._run_repository.get_by_run_id.return_value = None

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
            timeout=1,
        ):
            chunks.append(c)
        timeout_chunks = [
            c for c in chunks if c.type == "error" and "timeout" in c.content.lower()
        ]
        assert len(timeout_chunks) == 1

    @pytest.mark.asyncio
    async def test_stream_run_terminated_failed(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = None
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        assert len(chunks) == 1
        assert chunks[0].type == "error"
        assert "FAILED" in chunks[0].content

    @pytest.mark.asyncio
    async def test_stream_run_terminated_timeout(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = None
        run = MagicMock()
        run.status = "TIME_OUT"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        assert len(chunks) == 1
        assert chunks[0].type == "error"

    @pytest.mark.asyncio
    async def test_stream_run_terminated_aborted(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = None
        run = MagicMock()
        run.status = "ABORTED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        assert len(chunks) == 1
        assert chunks[0].type == "aborted"
        assert "ABORTED" in chunks[0].content

    @pytest.mark.asyncio
    async def test_stream_cache_get_exception(self):
        d = _make_dispatcher()
        d._cache_plugin.get.side_effect = RuntimeError("cache error")
        d._run_repository.get_by_run_id.return_value = None
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        assert len(chunks) >= 1

    @pytest.mark.asyncio
    async def test_stream_watermark_invalid_seq(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = "abc:text"
        d._run_repository.get_by_run_id.return_value = None
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        assert len(chunks) >= 1

    @pytest.mark.asyncio
    async def test_stream_cleanup_called(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = None
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)
        d._chunk_repository.delete_chunks_by_run.assert_called_once_with("run-1")

    @pytest.mark.asyncio
    async def test_stream_with_attachments_in_meta(self):
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = None
        run = MagicMock()
        run.status = "FAILED"
        d._run_repository.get_by_run_id.return_value = run

        att = Attachment(
            attachment_id="att_1",
            type="image",
            file_name="f.png",
            url="https://cdn.example.com/f",
        )

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
            attachments=[att],
        ):
            chunks.append(c)

        # Verify attachments were serialized into meta on queue insert
        d._queue_repository.insert_queue.assert_called_once()
        call_kwargs = d._queue_repository.insert_queue.call_args.kwargs
        assert "attachments" in call_kwargs["meta"]
        assert call_kwargs["meta"]["attachments"][0]["attachment_id"] == "att_1"

    @pytest.mark.asyncio
    async def test_stream_completed_drains_residual_when_watermark_write_failed(self):
        """水位 best-effort 写失败的场景：final chunk 的 watermark 未落库，缓存水位停在
        delta 的 seq；run 翻 COMPLETED 后消费侧应从 DB 兜底读出残留 final 并干净终止，
        而非挂起到 total timeout 丢掉已落库的输出。
        """
        d = _make_dispatcher()
        # watermark 停在 delta 的 seq：final 的水位 write 失败，缓存不再推进
        d._cache_plugin.get.return_value = "1:delta"
        delta_rec = MagicMock()
        delta_rec.seq = 1
        delta_rec.chunk_type = "delta"
        delta_rec.content = "hi"
        delta_rec.metadata = None
        final_rec = MagicMock()
        final_rec.seq = 2
        final_rec.chunk_type = "final"
        final_rec.content = "done"
        final_rec.metadata = None
        run = MagicMock()
        run.status = "COMPLETED"
        d._run_repository.get_by_run_id.return_value = run
        # 首轮按水位读回 delta；COMPLETED 兜底读回残留 final
        d._chunk_repository.get_chunks_after.side_effect = [[delta_rec], [final_rec]]

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)

        # delta 与 final 都已投递，且不在 final 之前喷出 "stream timeout"
        assert [c.type for c in chunks] == ["delta", "final"]
        assert chunks[0].content == "hi"
        assert chunks[1].content == "done"
        assert d._chunk_repository.get_chunks_after.call_count == 2

    @pytest.mark.asyncio
    async def test_stream_db_fallback_when_watermark_unavailable(self):
        """水位全程不可用（缓存抖动/读失败）时，消费侧应限频回查 DB、把已落库的
        chunks 投递出来并干净终止，而不是空转挂起。
        """
        d = _make_dispatcher()
        d._cache_plugin.get.return_value = None
        delta_rec = MagicMock()
        delta_rec.seq = 1
        delta_rec.chunk_type = "delta"
        delta_rec.content = "hi"
        delta_rec.metadata = None
        final_rec = MagicMock()
        final_rec.seq = 2
        final_rec.chunk_type = "final"
        final_rec.content = "done"
        final_rec.metadata = None
        run = MagicMock()
        run.status = "COMPLETED"
        d._run_repository.get_by_run_id.return_value = run
        d._chunk_repository.get_chunks_after.return_value = [delta_rec, final_rec]

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)

        # 水位缺失期间通过 DB 兜底读到 delta+final 并遇 final 干净终止
        assert [c.type for c in chunks] == ["delta", "final"]
        assert all(
            not (c.type == "error" and "timeout" in (c.content or "").lower())
            for c in chunks
        )

    @pytest.mark.asyncio
    async def test_stream_completed_drains_multi_page_residual(self):
        """run 已 COMPLETED 且消费侧落后超过单页（默认 50 行）时，兜底必须分页推进游标
        读出全部残留 chunk（含末页 final），再干净终止并清理，而不是只读首批就
        return 删掉 50 行之后的尾部。覆盖首页水位不推进的慢消费/晚启动场景。
        """
        d = _make_dispatcher()
        # 水位停在 0，主轮不触发 DB 读取，COMPLETED 兜底独占分页取数
        d._cache_plugin.get.return_value = "0:delta"

        def _rec(seq: int, chunk_type: str, content: str):
            rec = MagicMock()
            rec.seq = seq
            rec.chunk_type = chunk_type
            rec.content = content
            rec.metadata = None
            return rec

        page1 = [_rec(seq, "delta", f"d{seq}") for seq in range(1, 51)]
        page2 = [_rec(seq, "delta", f"d{seq}") for seq in range(51, 101)]
        page3 = [_rec(101, "final", "done")]
        d._chunk_repository.get_chunks_after.side_effect = [page1, page2, page3]
        run = MagicMock()
        run.status = "COMPLETED"
        d._run_repository.get_by_run_id.return_value = run

        chunks = []
        async for c in d.dispatch_send_stream(
            bot_service=MagicMock(),
            run_id="run-1",
            session_id="sess-1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
        ):
            chunks.append(c)

        # 全部 101 个 chunk（100 delta + 1 final）按序投递，无截断
        assert len(chunks) == 101
        assert [c.type for c in chunks[:100]] == ["delta"] * 100
        assert chunks[100].type == "final"
        assert chunks[100].content == "done"
        # 首尾内容未被错位
        assert chunks[0].content == "d1"
        assert chunks[99].content == "d100"
        # 分页推进游标共 3 次读取，收尾未再多余回查
        assert d._chunk_repository.get_chunks_after.call_count == 3
        # finally 仍执行清理
        d._chunk_repository.delete_chunks_by_run.assert_called_once_with("run-1")


class TestShouldCleanupChunks:
    def test_no_system_config_service(self):
        d = _make_dispatcher(system_config_service=None)
        assert d._should_cleanup_chunks() is True

    def test_config_service_raises(self):
        svc = MagicMock()
        svc.get_config.side_effect = RuntimeError("db error")
        d = _make_dispatcher(system_config_service=svc)
        assert d._should_cleanup_chunks() is True

    def test_config_returns_none(self):
        svc = MagicMock()
        svc.get_config.return_value = None
        d = _make_dispatcher(system_config_service=svc)
        assert d._should_cleanup_chunks() is True

    def test_config_true(self):
        svc = MagicMock()
        cfg = MagicMock()
        cfg.conf_value = "true"
        svc.get_config.return_value = cfg
        d = _make_dispatcher(system_config_service=svc)
        assert d._should_cleanup_chunks() is True

    def test_config_false(self):
        svc = MagicMock()
        cfg = MagicMock()
        cfg.conf_value = "false"
        svc.get_config.return_value = cfg
        d = _make_dispatcher(system_config_service=svc)
        assert d._should_cleanup_chunks() is False

    def test_config_true_with_whitespace(self):
        svc = MagicMock()
        cfg = MagicMock()
        cfg.conf_value = "  True  "
        svc.get_config.return_value = cfg
        d = _make_dispatcher(system_config_service=svc)
        assert d._should_cleanup_chunks() is True


class TestCleanupChunks:
    def test_cleanup_success(self):
        d = _make_dispatcher()
        d._cleanup_chunks("run-1")
        d._chunk_repository.delete_chunks_by_run.assert_called_once_with("run-1")

    def test_cleanup_exception(self):
        d = _make_dispatcher()
        d._chunk_repository.delete_chunks_by_run.side_effect = RuntimeError("db error")
        d._cleanup_chunks("run-1")


class TestCheckBackpressure:
    def test_no_limit(self):
        d = _make_dispatcher(max_queue_depth=0)
        d._check_backpressure("bot-1")

    def test_under_limit(self):
        d = _make_dispatcher(max_queue_depth=10)
        d._queue_repository.count_pending_by_bot.return_value = 5
        d._check_backpressure("bot-1")

    def test_at_limit_raises(self):
        d = _make_dispatcher(max_queue_depth=5)
        d._queue_repository.count_pending_by_bot.return_value = 5
        with pytest.raises(TooManyRequestsError):
            d._check_backpressure("bot-1")

    def test_over_limit_raises(self):
        d = _make_dispatcher(max_queue_depth=3)
        d._queue_repository.count_pending_by_bot.return_value = 10
        with pytest.raises(TooManyRequestsError):
            d._check_backpressure("bot-1")

    def test_query_fails_does_not_raise(self):
        d = _make_dispatcher(max_queue_depth=5)
        d._queue_repository.count_pending_by_bot.side_effect = RuntimeError("db error")
        d._check_backpressure("bot-1")


class TestEnqueueWork:
    def test_basic_enqueue(self):
        d = _make_dispatcher()
        d._enqueue_work("run-1", "bot-1", "sess-1", meta={"k": "v"})
        d._queue_repository.insert_queue.assert_called_once_with(
            run_id="run-1", bot_id="bot-1", session_id="sess-1", meta={"k": "v"}
        )

    def test_enqueue_no_meta(self):
        d = _make_dispatcher()
        d._enqueue_work("run-1", "bot-1", None)
        d._queue_repository.insert_queue.assert_called_once_with(
            run_id="run-1", bot_id="bot-1", session_id=None, meta=None
        )

    def test_enqueue_injects_traceparent_when_tracer_active(self):
        """When a trace span is active, inject_context produces a carrier
        that gets written into meta["traceparent"]."""
        carrier = {"traceparent": "00-abc-def-03"}
        mock_tracer = MagicMock()
        mock_tracer.inject_context = MagicMock(side_effect=lambda c: c.update(carrier))
        d = _make_dispatcher()
        with patch(
            "secbaas.community.core.service.bot_run."
            "_queue_task_message_dispatcher.get_tracer_plugin",
            return_value=mock_tracer,
        ):
            d._enqueue_work("run-1", "bot-1", "sess-1", meta={"k": "v"})
        args = d._queue_repository.insert_queue.call_args
        assert args.kwargs["meta"]["traceparent"] == carrier
        assert args.kwargs["meta"]["k"] == "v"

    def test_enqueue_injects_traceparent_into_none_meta(self):
        """When meta is None and tracer produces a carrier, a fresh dict
        is created with traceparent."""
        carrier = {"traceparent": "00-abc-def-03"}
        mock_tracer = MagicMock()
        mock_tracer.inject_context = MagicMock(side_effect=lambda c: c.update(carrier))
        d = _make_dispatcher()
        with patch(
            "secbaas.community.core.service.bot_run."
            "_queue_task_message_dispatcher.get_tracer_plugin",
            return_value=mock_tracer,
        ):
            d._enqueue_work("run-1", "bot-1", None)
        args = d._queue_repository.insert_queue.call_args
        assert args.kwargs["meta"] == {"traceparent": carrier}


class TestEnqueueWorkWithAttachments:
    """Tests for _enqueue_work meta dict including/omitting attachments."""

    @pytest.mark.asyncio
    async def test_enqueue_work_includes_attachments_in_meta(self):
        """meta dict includes 'attachments' key when attachments are provided."""
        d = _make_dispatcher()
        att1 = Attachment(
            attachment_id="att_1",
            type="image",
            file_name="f1.png",
            url="https://cdn.example.com/f1",
        )
        att2 = Attachment(
            attachment_id="att_2",
            type="document",
            file_name="f2.pdf",
            url="https://cdn.example.com/f2",
        )
        await d.dispatch_send(
            bot_service=MagicMock(),
            run_id="r1",
            session_id="s1",
            message="hello",
            binding_info=_make_binding_info(),
            timeout=30,
            bot_id="bot-1",
            attachments=[att1, att2],
        )
        d._queue_repository.insert_queue.assert_called_once()
        call_kwargs = d._queue_repository.insert_queue.call_args.kwargs
        meta = call_kwargs["meta"]

        assert "attachments" in meta
        assert len(meta["attachments"]) == 2

        # Verify serialization format: list of dict (dataclasses.asdict output)
        assert isinstance(meta["attachments"][0], dict)
        assert meta["attachments"][0]["attachment_id"] == "att_1"
        assert meta["attachments"][0]["type"] == "image"
        assert meta["attachments"][0]["file_name"] == "f1.png"
        assert meta["attachments"][0]["url"] == "https://cdn.example.com/f1"

        assert isinstance(meta["attachments"][1], dict)
        assert meta["attachments"][1]["attachment_id"] == "att_2"

        # Verify existing meta fields still present
        assert meta["request_type"] == "chat"
        assert "bot_options" in meta

    @pytest.mark.asyncio
    async def test_enqueue_work_no_attachments_when_none(self):
        """meta dict does not include 'attachments' key when attachments is None."""
        d = _make_dispatcher()
        await d.dispatch_send(
            bot_service=MagicMock(),
            run_id="r1",
            session_id="s1",
            message="hello",
            binding_info=_make_binding_info(),
            bot_id="bot-1",
            attachments=None,
        )
        d._queue_repository.insert_queue.assert_called_once()
        call_kwargs = d._queue_repository.insert_queue.call_args.kwargs
        meta = call_kwargs["meta"]

        assert "attachments" not in meta
