"""Special IDs route before teclaw encoding, without changing caller authority."""
import base64

import pytest

from agentclaw.community.adapters.http.openapi_v1.engine_runtime.sessions import router
from agentclaw.community.core.engine_runtime.models import EngineResult
from .conftest import BOT, OWNER, ok

RAW_ID = "dingtalk:synthetic-bot:g:cidABC/DEF+==:other-user"
ENCODED = base64.urlsafe_b64encode(RAW_ID.encode()).decode().rstrip("=")


@pytest.mark.parametrize("engine", ["teclaw", "openclaw", "claude_code"])
@pytest.mark.parametrize(("method", "suffix", "body"), [
    ("GET", "/messages", None), ("DELETE", "", None),
    ("GET", "", None), ("PATCH", "", {"title": "renamed"}),
    ("DELETE", "/messages", None), ("PUT", "/favorite", None),
    ("DELETE", "/favorite", None),
])
def test_encoded_session_operations_preserve_id_and_stage(make_client, relay, method, suffix, body, engine):
    relay.set_active_engine(engine)
    relay.set_bot_type("service")
    relay.add_operator("collaborator")
    relay.results = [EngineResult(data={"id": RAW_ID})]
    client = make_client(router, caller="collaborator")
    response = client.request(
        method, f"/openapi/v1/bots/{BOT}/sessions/{ENCODED}{suffix}",
        params={"owner_id": OWNER, "session_id_encoding": "base64url", "stage": "draft"},
        **({"json": body} if body else {}),
    )
    ok(response)
    expected = (f"/api/session-favorites/{ENCODED}" if suffix == "/favorite" else
                f"/api/sessions/{ENCODED}{'/update' if method == 'PATCH' else suffix}")
    assert relay.calls[-1]["path"] == expected
    assert relay.calls[-1]["stage"] == "draft"
    assert relay.calls[-1]["owner_id"] == OWNER


def test_encoding_does_not_authorize_a_stranger(make_client, relay):
    client = make_client(router, caller="stranger")
    response = client.delete(
        f"/openapi/v1/bots/{BOT}/sessions/{ENCODED}",
        params={"owner_id": OWNER, "session_id_encoding": "base64url"},
    )
    assert response.status_code in (403, 404)
    assert relay.calls == []


@pytest.mark.parametrize("encoded", ["%%%", "ab", "_w", "YWJj=", "YWJj+"])
def test_invalid_encoding_rejected_before_forward(make_client, relay, encoded):
    client = make_client(router)
    response = client.get(
        f"/openapi/v1/bots/{BOT}/sessions/{encoded}/messages",
        params={"session_id_encoding": "base64url"},
    )
    assert response.status_code == 422
    assert relay.calls == []


def test_unmarked_base64_looking_id_is_not_decoded(make_client, relay):
    client = make_client(router)
    relay.results = [EngineResult(data=[])]
    ok(client.get(f"/openapi/v1/bots/{BOT}/sessions/YWJj/messages"))
    assert relay.paths == ["/api/sessions/YWJj/messages"]
