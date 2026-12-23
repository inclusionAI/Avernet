"""E2E: a DESTROY that arrives during an in-flight publish is queued, not refused.

Regression for the leaked-sandbox defect. The sequence that leaked:

1. ``POST /api/v1/bots`` creates a CREATE publish, status PENDING.
2. ``POST /api/v1/bots/{uuid}/destroy`` while that publish is still live.
3. The publish layer answered 409 ``PUBLISH_CONFLICT`` ("a publish is already
   active for this Bot"), so no DESTROY was ever recorded.
4. The caller soft-deleted the Bot anyway; the CREATE later started the
   sandbox, which then had no owner and no reaper.

Now the DESTROY is accepted and carries ``extra_config.wait_for_publish_id``.
It stays PENDING while the blocker runs, then executes on its release — so the
sandboxes it planned at request time are actually retired.

Assertions go through the HTTP API only (publish detail + progress), because
the Bot row is soft-deleted once the destroy completes.

Requires the in-process ASGI transport with stub PaaS (e2e_asgi marker).
"""

import logging
import time
import uuid

import pytest

from tests.e2e.asgi.conftest import (
    APITestHelper,
    activate_bot,
    create_test_bot,
    wait_for_publish_status,
)

tlog = logging.getLogger("e2e.publish_queue")

pytestmark = [pytest.mark.e2e_asgi]


# ── Helpers ───────────────────────────────────────────────────────────────────


async def _destroy(
    api: APITestHelper, bot_uuid: str, *, auto_approve_publish: bool
) -> dict:
    """Destroy a Bot and return the destroy response data."""
    resp = await api.client.post(
        api.bot_url(bot_uuid) + "/destroy",
        params=api.params(),
        json={
            "operator": "e2e-test",
            "request_id": uuid.uuid4().hex,
            "auto_approve_publish": auto_approve_publish,
        },
    )
    assert resp.status_code == 200, (
        f"destroy refused: {resp.status_code} {resp.text} — a DESTROY that "
        f"arrives during an in-flight publish must be queued, never 409"
    )
    return resp.json()["data"]


async def _get_publish(api: APITestHelper, publish_id: int) -> dict:
    resp = await api.client.get(api.publish_url(publish_id), params=api.params())
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


async def _get_bot(api: APITestHelper, bot_uuid: str) -> dict:
    resp = await api.client.get(api.bot_url(bot_uuid), params=api.params())
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


async def _destroy_progress(api: APITestHelper, publish_id: int) -> dict:
    resp = await api.client.get(
        api.publish_url(publish_id) + "/progress",
        params={**api.params(), "include_devices": "true"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def _destroyed_device_ids(progress: dict) -> set[int]:
    """Device ids that carry a successful DESTROY record in this publish."""
    ids: set[int] = set()
    for batch in progress.get("device_details") or []:
        for record in batch.get("devices") or []:
            if record.get("event_type") != "DESTROY":
                continue
            if record.get("result_status") not in ("SUCCESS", "PROCESSING"):
                continue
            device_id = record.get("old_device_id") or record.get("device_id")
            if device_id is not None:
                ids.add(int(device_id))
    return ids


# ── Queue behaviour ───────────────────────────────────────────────────────────


class TestDestroyQueuedBehindRunningPublish:
    """A DELETE during CREATE is accepted, queued, and then executed."""

    @pytest.mark.asyncio
    async def test_destroy_during_create_retires_every_planned_sandbox(
        self, api: APITestHelper, unique_id: str
    ) -> None:
        t0 = time.monotonic()
        replica_count = 2
        bot = await create_test_bot(
            api, f"queued-destroy-{unique_id}", device_count=replica_count
        )
        bot_uuid = bot["bot_uuid"]
        create_publish_id = bot["publish_id"]
        status_before = await _get_bot(api, bot_uuid)

        # The CREATE is still PENDING: this DELETE is the racing one.
        destroy = await _destroy(api, bot_uuid, auto_approve_publish=True)
        destroy_publish_id = destroy["publish_id"]
        assert destroy_publish_id != create_publish_id

        # Accepted but queued, and the Bot is NOT reported as DESTROYING yet:
        # it is still being created, so that status would be a lie and would
        # race the in-flight publish's completion.
        queued = await _get_publish(api, destroy_publish_id)
        assert queued["publish_type"] == "DESTROY"
        assert queued["status"] == "PENDING", queued
        assert queued["extra_config"]["wait_for_publish_id"] == create_publish_id
        assert destroy["status"] == status_before["status"]
        assert destroy["status"] != "DESTROYING"

        # The blocker finishes; that terminal transition releases the queue.
        await activate_bot(api, bot)
        final_status = await wait_for_publish_status(
            api, destroy_publish_id, {"SUCCESS", "FAILED"}, timeout_seconds=10.0
        )
        assert final_status == "SUCCESS", (
            f"queued destroy {destroy_publish_id} ended {final_status}"
        )

        # The plan was materialized when the DESTROY was requested, so the
        # sandboxes the CREATE started are the ones the DESTROY retires. This
        # is the assertion that fails on the leaked-sandbox defect.
        progress = await _destroy_progress(api, destroy_publish_id)
        overall = progress.get("overall_progress") or {}
        assert overall.get("total_devices") == replica_count, (
            f"DESTROY planned {overall.get('total_devices')} of "
            f"{replica_count} replicas: {progress.get('device_details')}"
        )
        destroyed = _destroyed_device_ids(progress)
        assert len(destroyed) == replica_count, (
            f"queued DESTROY retired {len(destroyed)} of {replica_count} "
            f"sandboxes (ids={sorted(destroyed)})"
        )

        # Nothing owned the Bot any more — it must be gone, not left behind.
        resp = await api.client.get(api.bot_url(bot_uuid), params=api.params())
        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"]["error_code"] == "BOT_NOT_FOUND"

        tlog.info(f"[TIMING] queued-destroy: {time.monotonic() - t0:.2f}s")

    @pytest.mark.asyncio
    async def test_queued_destroy_waits_for_manual_approval(
        self, api: APITestHelper, unique_id: str
    ) -> None:
        """Without auto-approve, the release leaves the DESTROY for a human."""
        bot = await create_test_bot(
            api, f"queued-destroy-manual-{unique_id}", device_count=1
        )
        bot_uuid = bot["bot_uuid"]

        destroy = await _destroy(api, bot_uuid, auto_approve_publish=False)
        destroy_publish_id = destroy["publish_id"]

        queued = await _get_publish(api, destroy_publish_id)
        assert queued["status"] == "PENDING"
        assert queued["extra_config"]["wait_for_publish_id"] == bot["publish_id"]

        await activate_bot(api, bot)

        # The blocker is terminal, but nothing may auto-approve a publish an
        # operator did not approve — the queue only stops blocking it.
        still_pending = await _get_publish(api, destroy_publish_id)
        assert still_pending["status"] == "PENDING", still_pending

        resp = await api.client.post(
            api.publish_url(destroy_publish_id, "approve"),
            params=api.params(),
            json={"operator": "e2e-test", "request_id": uuid.uuid4().hex},
        )
        assert resp.status_code == 200, resp.text
        assert (
            await wait_for_publish_status(
                api, destroy_publish_id, {"SUCCESS", "FAILED"}, timeout_seconds=10.0
            )
            == "SUCCESS"
        )


class TestNonDestroyStillConflicts:
    """The queue is a DESTROY-only exemption; other types keep the 409."""

    @pytest.mark.asyncio
    async def test_scale_while_create_pending_is_still_rejected(
        self, api: APITestHelper, unique_id: str
    ) -> None:
        bot = await create_test_bot(
            api, f"queued-destroy-scale-{unique_id}", device_count=1
        )
        bot_uuid = bot["bot_uuid"]

        resp = await api.client.post(
            api.bot_url(bot_uuid) + "/scale",
            params=api.params(),
            json={
                "target_count": 2,
                "operator": "e2e-test",
                "request_id": uuid.uuid4().hex,
            },
        )
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"]["error_code"] == "PUBLISH_CONFLICT"

        # The pending CREATE is untouched and still the Bot's only publish.
        pending = await _get_publish(api, bot["publish_id"])
        assert pending["status"] == "PENDING"
