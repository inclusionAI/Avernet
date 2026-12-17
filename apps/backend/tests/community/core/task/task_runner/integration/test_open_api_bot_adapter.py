import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from agentclaw.community.core.task.task_runner.client.open_api_bot_adapter import (
    OpenApiAuthError, OpenApiBadRequestError, OpenApiBotAdapter, OpenApiError, OpenApiRateLimitError, OpenApiServerError, OpenApiTimeoutError, parse_bot_id,
)
from agentclaw.community.core.task.task_harness.runtime_probe import TaskRuntimeLivenessProbe
from agentclaw.community.core.task.task_runner.client.ports import BotFileAttachment, OpenApiBotError


class _Key:
    api_key = "ak1234567890"
    api_key_prefix = "ak12345678"
    base_url = "http://b:8890"
    cookie = "sess=1"
    referer = "http://b/"


def _adapter(handler):
    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, base_url="http://b:8890")
    return OpenApiBotAdapter(_Key(), http_client=client, ensure_grant=True)


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 200])
async def test_attachment_rejection_does_not_echo_download_url(status, caplog):
    caplog.set_level("INFO")
    attachment = BotFileAttachment(
        attachment_id="id", file_name="test.txt", size=1, sha256="a" * 64,
        url="https://files.example/test?signature=private", expires_at=1900000000000,
    )

    def reject(request):
        assert json.loads(request.content)["attachments"][0]["url"] == attachment.url
        return httpx.Response(status, json={"code": 1, "msg": attachment.url})

    with pytest.raises(OpenApiBotError) as exc:
        await _adapter(reject).send_message(
            bot_id="bot9:ent1", message="review", metadata={}, attachments=[attachment]
        )
    assert attachment.url not in str(exc.value) + caplog.text + repr(attachment)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "detail", "error"),
    [
        (404, "API Key 不存在", OpenApiBadRequestError),
        (401, "Unauthorized", OpenApiAuthError),
        (403, "Forbidden", OpenApiAuthError),
        (502, "Bad Gateway", OpenApiServerError),
    ],
)
async def test_revoke_keeps_unrelated_baas_errors(status, detail, error):
    adapter = _adapter(lambda _: httpx.Response(status, json={"detail": detail}))
    with pytest.raises(error):
        await adapter.revoke(bcs_bot_id="bot:owner", cookie="sess=1", referer="http://b/")


@pytest.mark.asyncio
async def test_revoke_is_idempotent_when_baas_reports_absent_grant():
    responses = iter((
        httpx.Response(200, json={"code": 0}),
        httpx.Response(404, json={"detail": "bot_id 不在 allowed_bots 中"}),
    ))
    adapter = _adapter(lambda _: next(responses))
    for _ in range(2):
        await adapter.revoke(bcs_bot_id="bot:owner", cookie="sess=1", referer="http://b/")


def test_parse_bot_id():
    assert parse_bot_id("bot9:ent1") == ("bot9", "ent1")


class _KeyNoPrefix:
    api_key = "ak1234567890"
    api_key_prefix = ""    # 未设置 → 回落取 api_key 前 8 位
    base_url = "http://b:8890"
    cookie = "sess=1"
    referer = "http://b/"


def test_ensure_grant_falls_back_to_api_key_prefix_when_unset():
    # api_key_prefix 为空时，URL 使用 api_key 前 8 位作为 prefix。
    seen: dict = {}

    def h(req):
        if req.method == "GET" and req.url.path.endswith("/allowed-bots"):
            seen["get_path"] = req.url.path
            return httpx.Response(200, json={"data": {"allowed_bots": ["bot9:ent1"]}})
        return httpx.Response(404)

    transport = httpx.MockTransport(h)
    client = httpx.AsyncClient(transport=transport, base_url="http://b:8890")
    a = OpenApiBotAdapter(_KeyNoPrefix(), http_client=client, ensure_grant=True)
    _run(a.ensure_grant("bot9:ent1"))  # 已 allowed → 不走 grant
    assert seen["get_path"] == "/api/v1/api-keys/ak123456/allowed-bots"


def test_ensure_grant_already_allowed():
    allowed = {"data": {"allowed_bots": ["bot9:ent1"]}}

    def h(req):
        return httpx.Response(200, json=allowed)

    a = _adapter(h)
    _run(a.ensure_grant("bot9:ent1"))  # 不抛


def test_ensure_grant_grants_when_missing():
    state = {"allowed": False}

    def h(req):
        if req.url.path.endswith("/allowed-bots") and req.method == "GET":
            return httpx.Response(200, json={"data": {"allowed_bots": [] if not state["allowed"] else ["bot9:ent1"]}})
        if req.url.path.endswith("/grant") and req.method == "POST":
            assert "sess=1" in req.headers.get("cookie", "")      # 登录态
            assert req.headers.get("referer") == "http://b/"
            state["allowed"] = True
            return httpx.Response(200, json={"data": {"bot_id": "bot9:ent1"}})
        return httpx.Response(404)

    _run(_adapter(h).ensure_grant("bot9:ent1"))
    assert state["allowed"] is True


def test_ensure_grant_403_raises_auth():
    def h(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": {"allowed_bots": []}})
        return httpx.Response(403)

    with pytest.raises(OpenApiAuthError):
        _run(_adapter(h).ensure_grant("bot9:ent1"))


def test_send_message_returns_run_id_and_uses_bearer():
    def h(req):
        assert req.url.path == "/openapi/v1/messages"
        assert req.headers["authorization"] == "Bearer ak1234567890"
        body = req.read()
        assert b'"bot_id":"bot9:ent1"' in body
        return httpx.Response(200, json={"data": {"message_id": "mid_77"}})

    rid = _run(_adapter(h).send_message(bot_id="bot9:ent1", message="hi", metadata={}))
    assert rid.run_id == "mid_77"
    assert rid.session_id is None


def test_send_message_forwards_session_id_when_present():
    def h(req):
        return httpx.Response(200, json={"data": {"message_id": "mid_77", "session_id": "s_99"}})

    rid = _run(_adapter(h).send_message(bot_id="bot9:ent1", message="hi", metadata={}))
    assert rid.run_id == "mid_77"
    assert rid.session_id == "s_99"


def test_cancel_run_aborts_openapi_run():
    def h(req):
        assert req.method == "POST"
        assert req.url.path == "/openapi/v1/runs/mid_77/abort"
        assert req.headers["authorization"] == "Bearer ak1234567890"
        return httpx.Response(200, json={"code": 0, "data": {"ok": True}})

    _run(_adapter(h).cancel_run("mid_77"))


def test_cancel_run_rejects_business_failure():
    def h(req):
        return httpx.Response(200, json={"code": 60001, "message": "run not found"})

    with pytest.raises(OpenApiError, match="cancel_run"):
        _run(_adapter(h).cancel_run("mid_77"))


def test_openapi_error_implements_port_error_contract():
    assert issubclass(OpenApiError, OpenApiBotError)


def test_send_message_normalizes_transport_failure():
    def h(req):
        raise httpx.ConnectError("connection failed", request=req)

    with pytest.raises(OpenApiError, match="transport failed") as exc_info:
        _run(
            _adapter(h).send_message(
                bot_id="bot9:ent1",
                message="hi",
                metadata={},
            )
        )

    assert isinstance(exc_info.value.__cause__, httpx.ConnectError)


def test_send_message_normalizes_non_json_response():
    def h(req):
        return httpx.Response(200, content=b"not-json")

    with pytest.raises(OpenApiError, match="not valid JSON") as exc_info:
        _run(
            _adapter(h).send_message(
                bot_id="bot9:ent1",
                message="hi",
                metadata={},
            )
        )

    assert isinstance(exc_info.value.__cause__, ValueError)


def test_send_message_rejects_non_object_data():
    def h(req):
        return httpx.Response(
            200,
            json={"code": 0, "data": ["unexpected"]},
        )

    with pytest.raises(OpenApiError, match="data must be a JSON object"):
        _run(
            _adapter(h).send_message(
                bot_id="bot9:ent1",
                message="hi",
                metadata={},
            )
        )


def test_send_message_forwards_runtime_metadata_without_putting_it_in_prompt():
    def h(req):
        body = json.loads(req.read())
        assert body["message"] == "execute task"
        assert body["metadata"] == {"task_id": "task-1", "node_id": "node-1"}
        return httpx.Response(200, json={"data": {"message_id": "mid_78"}})

    sent = _run(
        _adapter(h).send_message(
            bot_id="bot9:ent1",
            message="execute task",
            metadata={"task_id": "task-1", "node_id": "node-1"},
        )
    )
    assert sent.run_id == "mid_78"


def test_get_run_status_case_insensitive():
    def h(req):
        assert req.url.path == "/openapi/v1/messages/mid_77"
        return httpx.Response(200, json={"data": {"status": "COMPLETED", "result": {"content": "x"}}})

    d = _run(_adapter(h).get_run("mid_77"))
    assert d["status"] == "COMPLETED"


def test_server_error_raises():
    def h(req):
        return httpx.Response(500)

    with pytest.raises(OpenApiServerError):
        _run(_adapter(h).get_run("mid_77"))


@pytest.mark.asyncio
@pytest.mark.parametrize("status,error", [(403, OpenApiAuthError), (429, OpenApiRateLimitError), (503, OpenApiServerError)])
async def test_legacy_requests_keep_diagnostics_and_do_not_retry(status, error, caplog):
    caplog.set_level("INFO")
    requests = []

    def reply(req):
        requests.append(req.method)
        if req.method == "POST":
            assert json.loads(req.content) == {"bot_id": "b:1", "message": "hi", "metadata": {}}
        return httpx.Response(status, text="original-detail")

    bot = _adapter(reply)
    with pytest.raises(error, match=f"{status} original-detail"):
        await bot.send_message(bot_id="b:1", message="hi", metadata={})
    caplog.clear()
    with pytest.raises(error, match=f"{status} original-detail"):
        await bot.get_run("mid_77")
    assert requests == ["POST", "GET"]
    assert "original-detail" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 403, 429, 503])
async def test_sensitive_poll_redacts_only_the_requested_call(status, caplog):
    caplog.set_level("INFO")
    bot = _adapter(lambda req: httpx.Response(status, json={"code": "private-attachment-url"}))
    with pytest.raises(OpenApiBotError) as caught:
        await bot.get_run("mid_77", redact=True)
    assert "private-attachment-url" not in str(caught.value) + caplog.text
    assert caught.value.retryable == (status in (429, 503))
    with pytest.raises(OpenApiBotError, match="private-attachment-url"):
        await bot.get_run("different-run")


def test_wait_timeout_is_not_a_delivery_retry_signal():
    assert not OpenApiTimeoutError("wait expired").retryable


def test_send_and_wait_returns_completed_run():
    calls = {"n": 0}

    def h(req):
        if req.url.path == "/openapi/v1/messages" and req.method == "POST":
            return httpx.Response(200, json={"data": {"message_id": "mid_1"}})
        if req.url.path.endswith("/allowed-bots") and req.method == "GET":
            return httpx.Response(200, json={"data": {"allowed_bots": ["bot9:ent1"]}})
        if req.url.path.startswith("/openapi/v1/messages/mid") and req.method == "GET":
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(200, json={"data": {"status": "RUNNING"}})
            return httpx.Response(200, json={"data": {"status": "COMPLETED", "result": {"content": "ans"}}})
        return httpx.Response(404)

    a = _adapter(h)
    run = a.send_and_wait(bot_id="bot9:ent1", message="hi", timeout=2.0, poll_interval=0.001)
    assert run["status"] == "COMPLETED"
    assert run["result"]["content"] == "ans"
    assert calls["n"] >= 2  # 先 RUNNING 再 COMPLETED,至少轮询 2 次


def test_send_and_wait_async_uses_optional_defaults():
    """异步便捷接口只要求 bot_id/message；其余参数应保持可选默认值。"""
    def h(req):
        if req.url.path == "/openapi/v1/messages" and req.method == "POST":
            return httpx.Response(200, json={"data": {"message_id": "mid_default"}})
        if req.url.path.endswith("/allowed-bots") and req.method == "GET":
            return httpx.Response(200, json={"data": {"allowed_bots": ["bot9:ent1"]}})
        if req.url.path == "/openapi/v1/messages/mid_default" and req.method == "GET":
            return httpx.Response(200, json={"data": {"status": "COMPLETED"}})
        return httpx.Response(404)

    run = _run(_adapter(h).send_and_wait_async(bot_id="bot9:ent1", message="hi"))

    assert run["status"] == "COMPLETED"


def test_send_and_wait_timeout_raises():
    def h(req):
        if req.url.path == "/openapi/v1/messages" and req.method == "POST":
            return httpx.Response(200, json={"data": {"message_id": "mid_1"}})
        if req.url.path.endswith("/allowed-bots") and req.method == "GET":
            return httpx.Response(200, json={"data": {"allowed_bots": ["bot9:ent1"]}})
        if req.url.path.startswith("/openapi/v1/messages/mid") and req.method == "GET":
            return httpx.Response(200, json={"data": {"status": "RUNNING"}})
        return httpx.Response(404)

    a = _adapter(h)
    with pytest.raises(OpenApiTimeoutError):
        a.send_and_wait(bot_id="bot9:ent1", message="hi", timeout=0.05, poll_interval=0.001)


def test_send_and_wait_failed_returns_run():
    def h(req):
        if req.url.path == "/openapi/v1/messages" and req.method == "POST":
            return httpx.Response(200, json={"data": {"message_id": "mid_1"}})
        if req.url.path.endswith("/allowed-bots") and req.method == "GET":
            return httpx.Response(200, json={"data": {"allowed_bots": ["bot9:ent1"]}})
        if req.url.path.startswith("/openapi/v1/messages/mid") and req.method == "GET":
            return httpx.Response(200, json={"data": {"status": "FAILED", "error": "boom"}})
        return httpx.Response(404)

    a = _adapter(h)
    run = a.send_and_wait(bot_id="bot9:ent1", message="hi", timeout=2.0, poll_interval=0.001)
    assert run["status"] == "FAILED"
    assert run["error"] == "boom"


# ===== ACE 网关后的真实 host 需在 Bearer 之外带 Cookie/Referer;adapter 各请求须透传 key 的 cookie/referer =====
def test_send_message_forwards_cookie_and_referer():
    seen: dict = {}

    def h(req):
        if req.url.path == "/openapi/v1/messages":
            seen["cookie"] = req.headers.get("cookie")
            seen["referer"] = req.headers.get("referer")
            return httpx.Response(200, json={"data": {"message_id": "mid_ck"}})
        return httpx.Response(404)

    rid = _run(_adapter(h).send_message(bot_id="bot9:ent1", message="hi", metadata={}))
    assert rid.run_id == "mid_ck"
    assert seen["cookie"] == "sess=1"
    assert seen["referer"] == "http://b/"


def test_get_run_forwards_cookie_and_referer():
    seen: dict = {}

    def h(req):
        if req.url.path == "/openapi/v1/messages/mid_77":
            seen["cookie"] = req.headers.get("cookie")
            seen["referer"] = req.headers.get("referer")
            return httpx.Response(200, json={"data": {"status": "COMPLETED"}})
        return httpx.Response(404)

    _run(_adapter(h).get_run("mid_77"))
    assert seen["cookie"] == "sess=1"
    assert seen["referer"] == "http://b/"


def test_ensure_grant_get_forwards_cookie_and_referer():
    seen: dict = {}

    def h(req):
        if req.method == "GET" and req.url.path.endswith("/allowed-bots"):
            seen["cookie"] = req.headers.get("cookie")
            seen["referer"] = req.headers.get("referer")
            return httpx.Response(200, json={"data": {"allowed_bots": ["bot9:ent1"]}})
        return httpx.Response(404)

    _run(_adapter(h).ensure_grant("bot9:ent1"))
    assert seen["cookie"] == "sess=1"
    assert seen["referer"] == "http://b/"


# ===== 业务信封校验:HTTP 200 但 code!=0 / 无 message_id 不可当成功吞成 run_id=None(否则 get_run(None) 报误导 404) =====
def test_send_message_raises_when_no_message_id():
    def h(req):
        # HTTP 200 但无 message_id(模拟 ACE 登录门回 USER_NOT_LOGIN、或未授权回空 data)
        return httpx.Response(200, json={"code": 0, "data": {}})

    with pytest.raises(OpenApiError):
        _run(_adapter(h).send_message(bot_id="bot9:ent1", message="hi", metadata={}))


def test_send_message_raises_on_nonzero_business_code():
    def h(req):
        # HTTP 200 但业务 code 非 0(如 bot 未在 allowed_bots → 403 业务信封)
        return httpx.Response(200, json={"code": 40301, "message": "bot not in allowed_bots", "data": None})

    with pytest.raises(OpenApiError):
        _run(_adapter(h).send_message(bot_id="bot9:ent1", message="hi", metadata={}))


def test_ensure_grant_skipped_by_default():
    # 默认 ensure_grant=False(OOB 预授权模式):不发 allowed-bots GET/grant,直接 return。
    # admin allowed-bots 端点只认 Human Cookie,corp 无 cookie 时 Bearer-only 会 500;
    # prod 假定 bot 已 OOB 预授权 → ensure_grant 默认跳过,直进 send_message(dispatch 端点认 Bearer)。
    seen: dict = {}

    def h(req):
        seen["path"] = req.url.path
        return httpx.Response(200, json={"data": {"allowed_bots": []}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(h), base_url="http://b:8890")
    a = OpenApiBotAdapter(_Key(), http_client=client)  # 默认 ensure_grant=False
    _run(a.ensure_grant("bot9:ent1"))
    assert "allowed-bots" not in seen.get("path", ""), f"默认应跳过 ensure_grant,却发了 {seen.get('path')!r}"




def test_owned_client_pinned_reused_same_loop_isolated_across_loops():
    """跨事件循环复用同一 httpx.AsyncClient 会抛 `RuntimeError: ... bound to a different event loop`
    (生产:harness/scheduler/recovery 经 asyncio.run,HTTP 经 new_event_loop,共同驱动同一 adapter)。
    _client_for_current_loop 把自建 client pin 到首个 loop(同 loop 复用,保留连接池),其它 loop 用一次性
    client(对齐 BcsHttpAdapter 同款修复)。
    """
    import asyncio

    a = OpenApiBotAdapter(_Key())  # 未注入 client → 自建,_owns_client=True(生产路径)

    async def take():
        async with a._client_for_current_loop() as c:
            return c

    # 首个持久 loop:pin,多次取复用同一持久 client(保留连接池)
    loop_a = asyncio.new_event_loop()
    c_a1 = c_a2 = None
    try:
        c_a1 = loop_a.run_until_complete(take())
        c_a2 = loop_a.run_until_complete(take())
    finally:
        loop_a.close()
    assert c_a1 is c_a2, "同一(首个)loop 内应复用 pinned 持久 client"

    # 另一 loop(与首个不同):一次性独立 client,不得与首个 loop 的 client 共享
    loop_b = asyncio.new_event_loop()
    c_b = None
    try:
        c_b = loop_b.run_until_complete(take())
    finally:
        loop_b.close()
    assert c_b is not c_a1, "跨 loop 不得共享连接池(否则抛 different event loop)"
    assert a._client_loop is not None


def test_send_message_uses_loop_compatible_client_across_event_loops(monkeypatch):
    """Real adapter requests must not reuse an owned AsyncClient across loops."""
    import agentclaw.community.core.task.task_runner.client.open_api_bot_adapter as module

    created = []
    used = []

    class _LoopBoundClient:
        def __init__(self, **kwargs):
            self.base_url = httpx.URL(kwargs.get("base_url", "http://b:8890"))
            self.timeout = kwargs.get("timeout")
            self._bound_loop = None
            created.append(self)

        async def post(self, *args, **kwargs):
            loop = asyncio.get_running_loop()
            if self._bound_loop is None:
                self._bound_loop = loop
            elif self._bound_loop is not loop:
                raise RuntimeError("client used from a different event loop")
            used.append(self)
            return httpx.Response(
                200,
                json={"data": {"message_id": "run-1"}},
            )

        async def aclose(self):
            return None

    monkeypatch.setattr(module.httpx, "AsyncClient", _LoopBoundClient)
    adapter = OpenApiBotAdapter(_Key())

    async def send():
        return await adapter.send_message(bot_id="bot9:ent1", message="hi", metadata={})

    assert _run(send()).run_id == "run-1"
    assert _run(send()).run_id == "run-1"
    assert len(created) == 2
    assert used[0] is created[0]
    assert used[1] is created[1]


def test_injected_client_kept_across_loops():
    """注入的 client(测试 MockTransport)由调用方管理 loop 绑定;_client_for_current_loop 原样返回同一
    client,跨 loop 不变、永不重建。"""
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"data": {}}))
    injected = httpx.AsyncClient(transport=transport, base_url="http://b:8890")
    a = OpenApiBotAdapter(_Key(), http_client=injected, ensure_grant=True)

    async def take():
        async with a._client_for_current_loop() as c:
            return c

    assert _run(take()) is injected
    assert _run(take()) is injected  # 跨 loop 仍是注入的同一 client


# ===== get_session_messages:引擎侧会话明细读口(GET /openapi/v1/sessions/{sid}/messages,Bearer) =====
_SID = "agent:main:session:8ccd0594-032e-4266-a42b-cee2ec833562:user:35983"


def test_get_session_messages_encodes_path_and_forwards_query_headers():
    """冒号型引擎 session key percent-encode 进 path;Bearer/Cookie/Referer 照透传;bot_id/limit 进 query。"""
    seen: dict = {}

    def h(req):
        seen["path"] = req.url.raw_path.decode("ascii").split("?")[0]  # raw_path 保留 %3A 编码形态
        seen["params"] = dict(req.url.params)
        seen["auth"] = req.headers.get("authorization")
        seen["cookie"] = req.headers.get("cookie")
        seen["referer"] = req.headers.get("referer")
        return httpx.Response(200, json={"code": 0, "data": {"messages": [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "done"},
        ], "total": 2, "has_more": False}})

    msgs = _run(_adapter(h).get_session_messages(_SID, limit=50, bot_id="bot9:ent1"))
    assert seen["path"] == (
        "/openapi/v1/sessions/agent%3Amain%3Asession%3A8ccd0594-032e-4266-a42b-"
        "cee2ec833562%3Auser%3A35983/messages"
    )
    assert seen["params"]["limit"] == "50"
    assert seen["params"]["bot_id"] == "bot9:ent1"
    assert seen["auth"] == "Bearer ak1234567890"
    assert seen["cookie"] == "sess=1"
    assert seen["referer"] == "http://b/"
    assert msgs == [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "done"}]


def test_get_session_messages_forwards_lifecycle_stage_when_present():
    """评测 draft 会话读回同 stage 历史;未传时保持既有 online 默认语义。"""
    seen: dict = {}

    def h(req):
        seen["params"] = dict(req.url.params)
        return httpx.Response(200, json={"code": 0, "data": {"messages": []}})

    _run(_adapter(h).get_session_messages(_SID, lifecycle_stage="draft"))
    assert seen["params"]["lifecycle_stage"] == "draft"

    _run(_adapter(h).get_session_messages(_SID, lifecycle_stage=""))
    assert seen["params"] == {"limit": "50"}


def test_get_session_messages_omits_bot_id_when_none():
    seen: dict = {}

    def h(req):
        seen["params"] = dict(req.url.params)
        return httpx.Response(200, json={"code": 0, "data": {"messages": []}})

    msgs = _run(_adapter(h).get_session_messages(_SID))
    assert "bot_id" not in seen["params"]
    assert msgs == []


def test_get_session_messages_clamps_limit_to_baas_range():
    """BaaS Query 校验 ge=1 le=1000:越界 limit 须预夹,不打到 422。"""
    captured: list[str] = []

    def h(req):
        captured.append(dict(req.url.params)["limit"])
        return httpx.Response(200, json={"code": 0, "data": {"messages": []}})

    _run(_adapter(h).get_session_messages(_SID, limit=5000))
    _run(_adapter(h).get_session_messages(_SID, limit=0))
    _run(_adapter(h).get_session_messages(_SID, limit=None))
    assert captured == ["1000", "1", "50"]


def test_get_session_messages_raises_on_nonzero_business_code():
    def h(req):
        # HTTP 200 但业务 code 非 0(如 bot 不在 allowed_bots / Session not exist 信封)
        return httpx.Response(200, json={"code": 40401, "message": "session not found", "data": None})

    with pytest.raises(OpenApiError):
        _run(_adapter(h).get_session_messages(_SID, bot_id="bot9:ent1"))


def test_get_session_messages_http_errors_mapped():
    """404 会话/绑定不存在 → BadRequestError;500 → ServerError(沿用 _map_status 既有映射)。"""
    with pytest.raises(OpenApiBadRequestError):
        _run(_adapter(lambda req: httpx.Response(404)).get_session_messages(_SID))
    with pytest.raises(OpenApiServerError):
        _run(_adapter(lambda req: httpx.Response(500)).get_session_messages(_SID))


@pytest.mark.parametrize("stage", ["draft", "online"])
def test_runtime_status_query_uses_baas_only_and_preserves_stage(stage):
    def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/openapi/v1/sessions/runtime/status"
        assert request.url.params["session_id"] == "agent:main:session:s/user:u"
        assert request.url.params["bot_id"] == "b:u"
        assert request.url.params["lifecycle_stage"] == stage
        assert request.headers["Authorization"] == "Bearer ak1234567890"
        return httpx.Response(200, json={"code": 0, "data": {
            "session_id": request.url.params["session_id"], "found": True,
            "run_id": "engine-run", "state": "running", "started_at": 1000,
            "last_event_seq": 7,
        }})
    result = _run(_adapter(handler).get_session_runtime_status(
        "agent:main:session:s/user:u", bot_id="b:u", lifecycle_stage=stage,
    ))
    assert result.last_event_seq == 7


@pytest.mark.parametrize("data", [
    {"session_id": "wrong", "found": False, "reason": "NO_ACTIVE_RUN"},
    {"session_id": "s", "found": True},
    {"session_id": "s", "found": True, "run_id": "r", "state": "running", "started_at": 1, "last_event_seq": True},
])
def test_runtime_status_rejects_malformed_or_wrong_session(data):
    adapter = _adapter(lambda request: httpx.Response(200, json={"code": 0, "data": data}))
    with pytest.raises((OpenApiError, ValueError)):
        _run(adapter.get_session_runtime_status("s"))


@pytest.mark.parametrize("failure", [
    401, 403, 404, 405, 503, "timeout", "business", "malformed", "wrong_session", "not_found",
])
def test_runtime_status_failures_fall_back_through_real_adapter(failure):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        assert request.url.params["bot_id"] == "b:u"
        assert request.url.params["lifecycle_stage"] == "draft"
        if request.url.path == "/openapi/v1/sessions/runtime/status":
            if isinstance(failure, int):
                return httpx.Response(failure, json={"message": "unavailable"})
            if failure == "timeout":
                raise httpx.ReadTimeout("status unavailable", request=request)
            if failure == "business":
                return httpx.Response(200, json={"code": 50001, "data": None})
            if failure == "malformed":
                return httpx.Response(200, text="invalid JSON")
            return httpx.Response(200, json={"code": 0, "data": {
                "session_id": "wrong" if failure == "wrong_session" else "s1",
                "found": False, "reason": "UNSUPPORTED_ENGINE",
            }})
        assert request.url.path == "/openapi/v1/sessions/s1/messages"
        return httpx.Response(200, json={"code": 0, "data": {"messages": [{"id": "m1"}]}})

    node = SimpleNamespace(run_info=SimpleNamespace(
        assignee="b", extend_props={
            "session_id": "s1", "assignee_owner_id": "u", "lifecycle_stage": "draft",
        },
    ))
    result = _run(TaskRuntimeLivenessProbe(bot=_adapter(handler)).probe(node))
    assert calls == ["/openapi/v1/sessions/runtime/status", "/openapi/v1/sessions/s1/messages"]
    assert result.state == "active"
    assert result.source == "openapi_bot.session_fallback"
    assert result.baseline_reset
    assert not result.progressed


@pytest.mark.parametrize("failure", [None, 404, "business", "malformed"])
def test_runtime_status_logs_metadata_without_response_body_or_credentials(caplog, failure):
    caplog.set_level("INFO")
    private_marker = "private-response-content-must-not-be-logged"

    def handler(request):
        if failure == "malformed":
            return httpx.Response(200, text=private_marker)
        data = {"session_id": "s1", "found": False, "reason": "UNSUPPORTED_ENGINE"}
        return httpx.Response(failure if isinstance(failure, int) else 200, json={
            "code": 50001 if failure == "business" else 0, "data": data, "message": private_marker,
        })

    adapter = _adapter(handler)
    if failure is None:
        result = _run(adapter.get_session_runtime_status("s1", bot_id="b:u", lifecycle_stage="draft"))
        assert not result.found
        assert "found=False reason=UNSUPPORTED_ENGINE" in caplog.text
    else:
        with pytest.raises((OpenApiError, ValueError)):
            _run(adapter.get_session_runtime_status("s1", bot_id="b:u", lifecycle_stage="draft"))
        assert "runtime_status failed" in caplog.text
    assert "session=s1 bot=b:u stage=draft" in caplog.text
    assert "http_status=" in caplog.text
    assert private_marker not in caplog.text
    assert _Key.api_key not in caplog.text
    assert _Key.cookie not in caplog.text
