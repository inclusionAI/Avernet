"""Unit contracts for the live release journey's HTTP listener selection."""

import json
from types import SimpleNamespace

import httpx
import pytest

from tests.e2e import service_bot_release_support as support


@pytest.fixture
def release(monkeypatch):
    requests = []
    responses = []
    client_type = httpx.Client

    def handle(request):
        requests.append(request)
        status, envelope = responses.pop(0)
        return httpx.Response(status, json=envelope)

    def client(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        return client_type(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(support.httpx, "Client", client)
    owner = client_type(
        base_url="http://127.0.0.1:12004",
        cookies={"staff_id": "owner", "nick_name": "Owner", "unrelated": "omit"},
        transport=httpx.MockTransport(
            lambda request: pytest.fail("Legacy request reached public Gateway")
        ),
    )

    def expect(_description, actual, expected):
        assert actual == expected

    journey = support.ReleaseJourney(
        None,
        SimpleNamespace(staff_id="owner", run_id="unit"),
        owner,
        None,
        ["kubectl"],
        SimpleNamespace(expect=expect),
        legacy_url="http://127.0.0.1:12009",
    )
    journey.bot_id = "bot"
    yield journey, requests, responses
    owner.close()


def test_binding_uses_legacy_listener_and_tracks_handle(release, monkeypatch):
    journey, requests, responses = release
    responses.append(
        (
            200,
            {
                "success": True,
                "data": {
                    "publish_id": None,
                    "device_provider": "baas",
                    "device_id": "handle",
                },
            },
        )
    )
    monkeypatch.setattr(
        support.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps({"items": []})),
    )

    assert journey.binding("draft", None) == "handle"
    assert journey.baas_ids == {"handle"}
    (request,) = requests
    assert str(request.url) == (
        "http://127.0.0.1:12009/api/service-bot/publish/bot/binding"
        "?owner_id=owner&stage=draft"
    )
    assert request.method == "GET"
    assert request.headers["cookie"] == "staff_id=owner; nick_name=Owner"


@pytest.mark.parametrize(
    "method,suffix",
    [
        ("POST", "/publication/scale"),
        ("GET", "/publication/can-rollback"),
        ("POST", "/publication/rollback"),
    ],
)
def test_owner_actions_share_legacy_listener(release, method, suffix):
    journey, requests, responses = release
    responses.append((200, {"success": True, "data": {"accepted": True}}))
    assert journey.owner(method, suffix, params={"owner_id": "owner"}) == {
        "accepted": True,
    }
    (request,) = requests
    assert request.method == method
    assert request.url.path == support.PUBLISH + suffix
    assert request.url.port == 12009
    assert dict(request.url.params) == {"owner_id": "owner"}


def test_replica_configuration_preserves_json(release):
    journey, requests, responses = release
    responses.append(
        (
            200,
            {
                "success": True,
                "data": {
                    "service_bot_config": {"device_count": 2},
                },
            },
        )
    )
    journey.set_count(2)
    (request,) = requests
    assert request.url.path == support.PUBLISH + "/update-service-bot-config"
    assert request.url.port == 12009
    assert json.loads(request.content) == {
        "bot_id": "bot",
        "owner_id": "owner",
        "config_update": {"device_count": 2},
    }


@pytest.mark.parametrize(
    "status,envelope,message",
    [
        (404, {}, "publication action: HTTP 404"),
        (200, {"success": False, "error_code": "denied"}, "code=denied"),
    ],
)
def test_owner_rejects_failed_responses(release, status, envelope, message):
    journey, _, responses = release
    responses.append((status, envelope))
    with pytest.raises(AssertionError, match=message):
        journey.owner("GET", "/bot/binding")


def test_missing_listener_never_falls_back_to_gateway(release):
    journey, requests, _ = release
    journey.legacy_url = ""
    with pytest.raises(AssertionError, match="Set SIM_RELEASE_LEGACY_URL"):
        journey.binding("draft", None)
    assert requests == []


def test_fixture_marks_missing_listener_not_run(monkeypatch):
    monkeypatch.delenv("SIM_RELEASE_LEGACY_URL", raising=False)
    for name in (
        "SIM_BAAS_URL",
        "SIM_BAAS_TENANT",
        "SIM_KUBE_CONTEXT",
        "SIM_KUBE_NAMESPACE",
    ):
        monkeypatch.setenv(name, "configured")
    reasons = []
    with pytest.raises(pytest.skip.Exception, match="SIM_RELEASE_LEGACY_URL"):
        support.release_journey.__wrapped__(
            None, None, None, SimpleNamespace(mark_not_run=reasons.append)
        )
    assert reasons == ["Live release configuration missing: SIM_RELEASE_LEGACY_URL"]


@pytest.mark.parametrize(
    "legacy_url",
    ["http://127.0.0.1:12009/", "http://localhost:12009", "http://[::1]:12009"],
)
def test_fixture_passes_configured_listener(monkeypatch, legacy_url):
    for name, value in {
        "SIM_RELEASE_LEGACY_URL": legacy_url,
        "SIM_BAAS_URL": "http://127.0.0.1:12002",
        "SIM_BAAS_TENANT": "tenant",
        "SIM_KUBE_CONTEXT": "context",
        "SIM_KUBE_NAMESPACE": "simulator",
    }.items():
        monkeypatch.setenv(name, value)
    journey = support.release_journey.__wrapped__(
        None, SimpleNamespace(run_id="unit"), None, SimpleNamespace(expect=None)
    )
    try:
        assert journey.legacy_url == legacy_url.rstrip("/")
        assert journey.kube == ["kubectl", "--context", "context", "-n", "simulator"]
    finally:
        journey.baas.close()


@pytest.mark.parametrize(
    "legacy_url",
    [
        "https://localhost:12009",
        "http://example.com",
        "http://localhost/api",
        "http://user:password@localhost",
        "http://localhost?query=1",
        "http://localhost/#fragment",
    ],
)
def test_fixture_rejects_non_loopback_origins(monkeypatch, legacy_url):
    monkeypatch.setenv("SIM_RELEASE_LEGACY_URL", legacy_url)
    for name in (
        "SIM_BAAS_URL",
        "SIM_BAAS_TENANT",
        "SIM_KUBE_CONTEXT",
        "SIM_KUBE_NAMESPACE",
    ):
        monkeypatch.setenv(name, "configured")
    with pytest.raises(AssertionError, match="SIM_RELEASE_LEGACY_URL must be"):
        support.release_journey.__wrapped__(None, None, None, None)


def test_owner_requires_matching_login(release):
    journey, requests, _ = release
    journey.owner_client.cookies.set("staff_id", "different-owner")
    with pytest.raises(AssertionError, match="Simulator owner login is missing"):
        journey.owner("POST", "/publication/scale")
    assert requests == []
