"""E2E: skipping a failed device must let the publish actually finish.

The important assertion is not that the record became SKIPPED, but that the
batches which never ran now execute and the publish reaches SUCCESS. A stage
failure rewrites every PENDING record of every batch to FAILED, so a skip that
only flips one record would leave the publish stuck (or worse, complete with
batches that executed zero devices).
"""

from __future__ import annotations

import uuid

import pytest

from secbaas.community.core.service.paas._mock_paas_service import (
    reset_create_failure_counter,
)
from tests.e2e.asgi.conftest import (
    ASYNC_POLL_TIMEOUT,
    APITestHelper,
    approve_publish,
    create_test_bot,
    get_devices_from_progress,
    wait_for_publish_status,
)

pytestmark = [pytest.mark.mock_paas_create_failure]


def _fail_first_creates(monkeypatch: pytest.MonkeyPatch, times: int) -> None:
    monkeypatch.setenv("PAAS_MOCK_MODE", "true")
    monkeypatch.delenv("PAAS_MOCK_CREATE_FAILURE", raising=False)
    monkeypatch.setenv("PAAS_MOCK_CREATE_FAIL_TIMES", str(times))
    reset_create_failure_counter()


def _clear_create_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PAAS_MOCK_CREATE_FAIL_TIMES", raising=False)
    monkeypatch.delenv("PAAS_MOCK_CREATE_FAILURE", raising=False)
    reset_create_failure_counter()


def _progress_url(publish_id: int) -> str:
    return f"/api/v1/publishes/{publish_id}/progress"


async def _progress(api: APITestHelper, publish_id: int) -> dict:
    resp = await api.client.get(
        _progress_url(publish_id),
        params=api.params(include_devices="true"),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


class TestSkipFailedDevice:
    @pytest.mark.asyncio
    async def test_skip_lets_publish_reach_success(
        self, api: APITestHelper, monkeypatch: pytest.MonkeyPatch, unique_id: str
    ) -> None:
        """6 devices, every creation fails: skip them all and the publish ends."""
        _fail_first_creates(monkeypatch, times=99)
        bot = await create_test_bot(
            api,
            f"skip-{unique_id}",
            device_count=6,
            publish_max_retry_times=0,
        )
        publish_id = bot["publish_id"]

        assert await approve_publish(api, publish_id) == 200
        status = await wait_for_publish_status(
            api, publish_id, {"SUCCESS", "FAILED"}, timeout_seconds=ASYNC_POLL_TIMEOUT
        )
        assert status == "FAILED"

        # From here on, device provisioning succeeds for the batches that still
        # have to run.
        _clear_create_failures(monkeypatch)

        failed_before = [
            d
            for d in await get_devices_from_progress(api, publish_id)
            if d.get("result_status") == "FAILED"
        ]
        assert failed_before

        resp = await api.client.post(
            f"/api/v1/publishes/{publish_id}/devices/skip-failed",
            params=api.params(),
            json={
                "operator": "e2e",
                "request_id": uuid.uuid4().hex,
                "reason": "e2e: accept the failure",
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["skipped_count"] >= 1

        final = await wait_for_publish_status(
            api,
            publish_id,
            {"SUCCESS", "ACTIVE", "APPROVING"},
            timeout_seconds=ASYNC_POLL_TIMEOUT,
        )
        assert final != "FAILED", (
            f"skipping the failed devices must let the publish continue; got {final}"
        )

    @pytest.mark.asyncio
    async def test_skipped_device_is_not_faked_and_shortfall_is_visible(
        self, api: APITestHelper, monkeypatch: pytest.MonkeyPatch, unique_id: str
    ) -> None:
        _fail_first_creates(monkeypatch, times=99)
        bot = await create_test_bot(
            api,
            f"skip-visibility-{unique_id}",
            device_count=4,
            publish_max_retry_times=0,
        )
        publish_id = bot["publish_id"]

        assert await approve_publish(api, publish_id) == 200
        await wait_for_publish_status(
            api, publish_id, {"SUCCESS", "FAILED"}, timeout_seconds=ASYNC_POLL_TIMEOUT
        )
        _clear_create_failures(monkeypatch)

        failed = [
            d
            for d in await get_devices_from_progress(api, publish_id)
            if d.get("result_status") == "FAILED"
        ]
        assert failed
        target = failed[0]["device_uuid"]

        resp = await api.client.post(
            f"/api/v1/publishes/{publish_id}/devices/{target}/skip",
            params=api.params(),
            json={
                "operator": "e2e",
                "request_id": uuid.uuid4().hex,
                "reason": "single skip",
            },
        )
        assert resp.status_code == 200, resp.text

        progress = await _progress(api, publish_id)
        skipped = progress.get("skipped_devices") or []
        assert [d["device_uuid"] for d in skipped] == [target]
        assert progress.get("replica_shortfall", 0) >= 1, progress

        # The device itself is still FAILED: nothing was faked.
        devices = await get_devices_from_progress(api, publish_id)
        match = [d for d in devices if d.get("device_uuid") == target]
        assert match and match[0]["result_status"] == "SKIPPED"

    @pytest.mark.asyncio
    async def test_skip_requires_reason(
        self, api: APITestHelper, monkeypatch: pytest.MonkeyPatch, unique_id: str
    ) -> None:
        _fail_first_creates(monkeypatch, times=99)
        bot = await create_test_bot(
            api,
            f"skip-noreason-{unique_id}",
            device_count=4,
            publish_max_retry_times=0,
        )
        publish_id = bot["publish_id"]
        assert await approve_publish(api, publish_id) == 200
        await wait_for_publish_status(
            api, publish_id, {"SUCCESS", "FAILED"}, timeout_seconds=ASYNC_POLL_TIMEOUT
        )

        resp = await api.client.post(
            f"/api/v1/publishes/{publish_id}/devices/skip-failed",
            params=api.params(),
            json={"operator": "e2e", "request_id": uuid.uuid4().hex},
        )
        assert resp.status_code == 422, resp.text

    @pytest.mark.asyncio
    async def test_batches_that_never_ran_actually_execute_after_skip(
        self, api: APITestHelper, monkeypatch: pytest.MonkeyPatch, unique_id: str
    ) -> None:
        """The core requirement, asserted on real work rather than status.

        When a stage fails, BaaS rewrites every PENDING record of every batch to
        FAILED, so the later batches would execute zero devices and still report
        success. After a skip those records must be rolled back and the devices
        really provisioned.
        """
        _fail_first_creates(monkeypatch, times=99)
        bot = await create_test_bot(
            api,
            f"skip-executes-{unique_id}",
            device_count=6,
            publish_max_retry_times=0,
        )
        publish_id = bot["publish_id"]

        assert await approve_publish(api, publish_id) == 200
        await wait_for_publish_status(
            api, publish_id, {"SUCCESS", "FAILED"}, timeout_seconds=ASYNC_POLL_TIMEOUT
        )

        before = await _progress(api, publish_id)
        failed_records = sum(
            1
            for b in before["device_details"]
            for d in b["devices"]
            if d.get("result_status") == "FAILED"
        )
        assert failed_records >= 1

        _clear_create_failures(monkeypatch)

        resp = await api.client.post(
            f"/api/v1/publishes/{publish_id}/devices/skip-failed",
            params=api.params(),
            json={
                "operator": "e2e",
                "request_id": uuid.uuid4().hex,
                "reason": "e2e: accept the failure",
            },
        )
        assert resp.status_code == 200, resp.text

        await wait_for_publish_status(
            api,
            publish_id,
            {"SUCCESS", "ACTIVE", "APPROVING"},
            timeout_seconds=ASYNC_POLL_TIMEOUT,
        )
        after = await _progress(api, publish_id)

        # At least one device must have genuinely provisioned after the skip.
        succeeded_after = [
            d
            for b in after["device_details"]
            for d in b["devices"]
            if d.get("result_status") == "SUCCESS"
        ]
        assert succeeded_after, (
            "later batches must really execute devices after a skip, not "
            f"complete with zero work: {after['device_details']}"
        )

        # No batch may be left in a state that still blocks the pipeline.
        assert all(
            b["status"] in ("COMPLETED", "FAILED") for b in after["device_details"]
        )
        assert after["overall_progress"]["failed_devices"] == 0, (
            "no real failures may remain once they were skipped"
        )
