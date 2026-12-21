"""Regression tests for per-stage binding selection and source Bot identity."""
from types import SimpleNamespace

import pytest

from agentclaw.community.core.service_bot.repository.models import PublishStatus
from tests.community.core.cron.services.test_cron_preparation_concurrency import (
    _binding_record,
    _service,
)


def _list_service(bots, binding):
    svc = _service()
    svc._bot_provider.list_bots_by_owner_or_collaborator.return_value = {"items": bots}
    success = PublishStatus.SUCCESS.value
    svc._publish_repo.get_latest_by_source_bots_and_statuses.return_value = {
        (1, success): SimpleNamespace(id=11, status=success, ext={"binding": binding}),
    }
    svc._device_provider.get_devices_by_ids.side_effect = lambda *, binding_ids: {
        i: _binding_record(i) for i in binding_ids
    }
    svc._transport.invoke.side_effect = lambda *args, **kwargs: {
        "success": True, "data": [{"id": "job"}],
    }
    return svc


def _service_bot():
    return dict(id=1, bot_type="service", bot_id="default", binding_id=1, owner_id="owner")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "verify", ["bad", [5], True, -1, 1.5, pytest.param("9" * 5000, id="oversized")]
)
@pytest.mark.parametrize("stage", ["online", None])
async def test_invalid_retained_verify_is_isolated(verify, stage):
    other = dict(id=2, bot_type="personal", bot_id="other", binding_id=2, owner_id="owner")
    svc = _list_service([_service_bot(), other], {"verify": verify, "online": "3"})

    result = await svc.list_all_crons("owner", "", "all", runtime_stage=stage)

    expected = {("default", "online")}
    if stage is None:
        expected.update({("default", "draft"), ("other", None)})
    assert {(item["bot_id"], item.get("runtime_stage")) for item in result["data"]} == expected
    assert result["failed_targets"] == []
    ids = svc._device_provider.get_devices_by_ids.call_args.kwargs["binding_ids"]
    assert sorted(ids) == ([3] if stage else [1, 2, 3])
    svc._device_provider.get_device.assert_not_called()
    if stage == "online":
        fetch = svc._publish_repo.get_latest_by_source_bots_and_statuses
        assert fetch.call_args.args[1] == (PublishStatus.SUCCESS.value,)


@pytest.mark.asyncio
@pytest.mark.parametrize("binding", [{"online": {}}, ["bad"], None])
async def test_invalid_online_binding_only_fails_online(binding):
    svc = _list_service([_service_bot()], binding)
    validating = PublishStatus.VALIDATING.value
    svc._publish_repo.get_latest_by_source_bots_and_statuses.return_value[1, validating] = (
        SimpleNamespace(id=12, status=validating, ext={"binding": {"verify": "4", "online": 9}})
    )

    result = await svc.list_all_crons("owner", "", "all")

    assert [item["runtime_stage"] for item in result["data"]] == ["draft", "verify"]
    assert [(f["runtime_stage"], f["reason"]) for f in result["failed_targets"]] == [
        ("online", "binding_missing")
    ]
    svc._device_provider.get_devices_by_ids.assert_called_once_with(binding_ids=[1, 4])


@pytest.mark.asyncio
@pytest.mark.parametrize("service_first", [True, False])
async def test_online_uses_source_service_bot_even_with_namesake_desktop(service_first):
    service = _service_bot()
    desktop = dict(service, id=2, bot_type="desktop", binding_id=2)
    bots = [service, desktop] if service_first else [desktop, service]
    svc = _list_service(bots, {"online": 3})

    result = await svc.list_all_crons("owner", "", "all", runtime_stage="online")

    assert [item["id"] for item in result["data"]] == ["job"]
    svc._resolver.resolve_for_binding.assert_not_called()
    invoke = svc._resolver.resolve_for_binding_invoke
    invoke.assert_called_once()
    assert invoke.call_args.args == (3, "owner")
    assert invoke.call_args.kwargs["bot"] is service
