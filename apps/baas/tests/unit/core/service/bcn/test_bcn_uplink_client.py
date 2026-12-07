"""BcnUplinkClient 重试语义单元测试。

覆盖 ``_retry_request`` 的关键分支：
- 上游 tracer 等把传输层异常包装成普通异常（如 ``RuntimeError``）时仍可重试；
- ``TimeoutError`` / ``aiohttp.ClientError`` 传输异常走既有有界重试；
- 重试耗尽后抛出最后一次异常；
- ``asyncio.CancelledError`` 立即向上传播，不被吞掉或重试；
- 4xx 不重试；5xx 重试耗尽后抛 ``ClientResponseError``。
"""

from __future__ import annotations

import asyncio

import aiohttp
import pytest

from secbaas.community.api.bcn import ChatEvent
from secbaas.community.core.service.bcn.uplink import _uplink_client as ucl


class _FakeResp:
    def __init__(self, status: int):
        self.status = status
        self.request_info = None
        self.history: tuple[object, ...] = ()

    async def text(self) -> str:
        return f"body-{self.status}"


class _Ctx:
    """模拟 ``session.post(...)`` 返回的异步上下文管理器。"""

    def __init__(self, behavior: object):
        self._behavior = behavior

    async def __aenter__(self):
        if isinstance(self._behavior, BaseException):
            raise self._behavior
        return self._behavior

    async def __aexit__(self, *exc_info) -> bool:
        return False


class _FakeSession:
    def __init__(self, behaviors: list[object]):
        self._behaviors = list(behaviors)
        self.calls = 0
        self.closed = False

    def post(self, *args, **kwargs):
        self.calls += 1
        return _Ctx(self._behaviors.pop(0))


class _FakeSecret:
    def get_secret(self, key: str) -> str:
        return "tok"


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch):
    monkeypatch.setattr(ucl, "_BASE_BACKOFF", 0)


def _make_client(behaviors: list[object], max_retries: int = 3):
    cfg = ucl.BcnUplinkConfig(
        base_url="https://bcn.example", provider_id="prov", max_retries=max_retries
    )
    client = ucl.BcnUplinkClient(cfg, _FakeSecret())
    session = _FakeSession(behaviors)

    async def _get_session():
        return session

    client._get_session = _get_session  # type: ignore[assignment]
    return client, session


def _event() -> ChatEvent:
    return ChatEvent(run_id="run-1")


async def test_wrapped_exception_is_retried_then_raises():
    client, session = _make_client([RuntimeError("Error in aiohttp request")] * 3)

    with pytest.raises(RuntimeError):
        await client.send_event(_event(), bot_id="bot-1", event_id="evt-1")

    assert session.calls == 3


async def test_wrapped_exception_retries_then_succeeds():
    client, session = _make_client(
        [RuntimeError("Error in aiohttp request"), _FakeResp(200)]
    )

    resp = await client.send_event(_event(), bot_id="bot-1", event_id="evt-1")

    assert resp.ok is True
    assert session.calls == 2


async def test_timeout_error_retries_then_succeeds():
    client, session = _make_client([TimeoutError("timed out"), _FakeResp(200)])

    resp = await client.send_event(_event(), bot_id="bot-1", event_id="evt-1")

    assert resp.ok is True
    assert session.calls == 2


async def test_client_error_retries_then_succeeds():
    client, session = _make_client([aiohttp.ClientError("boom"), _FakeResp(200)])

    resp = await client.send_event(_event(), bot_id="bot-1", event_id="evt-1")

    assert resp.ok is True
    assert session.calls == 2


async def test_client_error_retried_then_raises():
    client, session = _make_client([aiohttp.ClientError("boom")] * 3)

    with pytest.raises(aiohttp.ClientError):
        await client.send_event(_event(), bot_id="bot-1", event_id="evt-1")

    assert session.calls == 3


async def test_cancelled_error_propagates_without_retry():
    client, session = _make_client([asyncio.CancelledError()])

    with pytest.raises(asyncio.CancelledError):
        await client.send_event(_event(), bot_id="bot-1", event_id="evt-1")

    assert session.calls == 1


async def test_4xx_not_retried():
    client, session = _make_client([_FakeResp(400)])

    resp = await client.send_event(_event(), bot_id="bot-1", event_id="evt-1")

    assert resp.ok is False
    assert session.calls == 1


async def test_5xx_retried_then_raises():
    client, session = _make_client([_FakeResp(500)] * 3)

    with pytest.raises(aiohttp.ClientResponseError):
        await client.send_event(_event(), bot_id="bot-1", event_id="evt-1")

    assert session.calls == 3