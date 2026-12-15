"""Owner baseline safety and cleanup isolation at the HTTP boundary."""

from unittest.mock import Mock, call

import pytest

from avernet_e2e.recorder import E2ERecorder, ResourceRegistry
from avernet_e2e.sim_client import SimApiClient, ensure_owner_baseline_bot

EMPTY = (200, {"data": {"items": []}})
PRESENT = (200, {"data": {"items": [{"bot_id": "first"}]}})
ACCEPTED = (202, {"data": {"bot_id": "first"}})
READY = (200, {"data": {"state": "READY"}})


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.delenv("SIM_ENSURE_BASELINE_BOT", raising=False)
    registry = ResourceRegistry()
    client = SimApiClient(
        gateway_url="https://sim.invalid",
        staff_id="000001",
        registry=registry,
        run_id="disposable-case",
    )
    monkeypatch.setattr(client, "request", Mock())
    yield client
    assert client.registry is registry
    assert client.run_id == "disposable-case"
    assert registry.cleanup_all() == {"status": "NOT_NEEDED", "items": []}


@pytest.fixture
def recorder():
    return E2ERecorder(case_id="baseline", layer="simulator")


def inventory(owner):
    return call(
        "GET", "/openapi/v1/bots", query={"user_id": owner.staff_id, "page_size": "1"}
    )


def test_existing_bot_is_untouched(owner, recorder):
    owner.request.return_value = PRESENT
    ensure_owner_baseline_bot(owner, recorder)
    assert owner.request.call_args_list == [inventory(owner)]


@pytest.mark.parametrize("flag", [None, "1", " true ", "yes"])
def test_seed_once_then_recheck(owner, recorder, monkeypatch, flag):
    if flag:
        owner.staff_id = "001"
        monkeypatch.setenv("SIM_ENSURE_BASELINE_BOT", flag)
    owner.request.side_effect = [EMPTY, ACCEPTED, READY, PRESENT, PRESENT]
    ensure_owner_baseline_bot(owner, recorder)
    ensure_owner_baseline_bot(owner, recorder)
    before, create, poll, after, repeat = owner.request.call_args_list
    assert before == after == repeat == inventory(owner)
    assert create.args == ("POST", "/openapi/v1/bots/with-manifest")
    assert create.kwargs["query"] == {"user_id": owner.staff_id}
    name = create.kwargs["body"]["bot_name"]
    assert name.startswith("sim-baseline-") and owner.run_id not in name
    assert poll == call(
        "GET",
        "/openapi/v1/bots/first/with-manifest/status",
        query={"user_id": owner.staff_id},
    )
    assert not recorder.blocked_reason


@pytest.mark.parametrize(
    "mode, outcome", [("fail", pytest.fail.Exception), ("skip", pytest.skip.Exception)]
)
@pytest.mark.parametrize("flag", [None, "0", "TRUE"])
def test_personal_owner_requires_opt_in(
    owner, recorder, monkeypatch, mode, outcome, flag
):
    owner.staff_id = "001"
    if flag:
        monkeypatch.setenv("SIM_ENSURE_BASELINE_BOT", flag)
    owner.request.return_value = EMPTY
    with pytest.raises(outcome):
        ensure_owner_baseline_bot(owner, recorder, fail_mode=mode)
    assert recorder.compute_business_status() == "BLOCKED"
    assert owner.request.call_args_list == [inventory(owner)]


@pytest.mark.parametrize("response", [(503, {}), (200, {"data": {"items": None}})])
def test_invalid_inventory_never_seeds(owner, recorder, response):
    owner.request.return_value = response
    with pytest.raises(AssertionError):
        ensure_owner_baseline_bot(owner, recorder)
    assert owner.request.call_args_list == [inventory(owner)]


@pytest.mark.parametrize(
    "responses",
    [
        [(503, {})],
        [(202, {"data": {}})],
        [(202, {"data": {"iframe_url": "private"}})],
        [ACCEPTED, TimeoutError("private")],
        [ACCEPTED, (200, {"data": {"state": "FAILED"}})],
        [ACCEPTED, READY, EMPTY],
        [ACCEPTED, READY, (503, {})],
    ],
)
def test_failed_seed_blocks_without_retry(owner, recorder, responses):
    owner.request.side_effect = [EMPTY, *responses]
    with pytest.raises(pytest.skip.Exception):
        ensure_owner_baseline_bot(owner, recorder)
    assert recorder.compute_business_status() == "BLOCKED"
    assert "private" not in recorder.blocked_reason
    assert owner.request.call_count == 1 + len(responses)
    assert sum(c.args[0] == "POST" for c in owner.request.call_args_list) == 1
