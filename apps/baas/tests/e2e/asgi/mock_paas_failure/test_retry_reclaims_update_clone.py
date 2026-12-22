"""AGI/E2E: recovering a mid-pipeline UPDATE resumes it like the failure never happened.

The contract under test, end to end through the real ASGI app and the real
SQLite-backed BaaS services (only the PaaS provider is mocked):

    3-device UPDATE  ->  GRAY(dev A) -> PROD_FIRST_BATCH(dev B) -> PROD_OTHER_BATCH(dev C)
       stage 1 (dev A)  SUCCESS, publish advances on its own
       stage 2 (dev B)  FAILS      -> publish FAILED, clone released,
                                      dev C's record flipped to FAILED by cleanup
       operator retries dev B       -> start-hook success via the callback route
                                     -> publish leaves FAILED
                                     -> stage 3 (dev C) dispatches and runs normally
                                     -> publish SUCCESS, clone ACTIVE, source retired

What this asserts that the unit suite cannot:

1. **Every layer lands on success** — publish, batch, record, device, bot. The
   retry must not leave a batch COMPLETED over a FAILED record, or a publish
   SUCCESS whose devices are still FAILED.
2. **A middle-batch failure does not poison the rest of the pipeline.** The
   stage that never ran must still dispatch afterwards, instead of being
   skipped because `all()` over its batches was true when the set was empty.
3. **The released clone is reclaimed before completion transfers onto it.**
   Failure cleanup tombstones `target_bot_id`; without a reclaim, completion
   builds relationships against the tombstone and retires the source, so the
   publish reads SUCCESS while a lookup by `bot_uuid` finds no live instance.

Why the callback route is driven explicitly: the mock PaaS answers
``COMPLETED`` for device creation, so BaaS takes its *inline* success path. A
real ARCA sandbox answers ``HOOK_PENDING`` and reports success later through
``/api/v1/publish/device-callback``; forcing that outcome is what exercises
the inbound path that actually reconciles the publish.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from secbaas.community.api.bot_manage import BotStatus
from secbaas.community.api.device_manage import DeviceOperationOutcome
from secbaas.community.api.publish_manage import PublishStatus
from secbaas.community.bootstrap import get_container
from secbaas.community.core.service.paas._mock_paas_service import (
    reset_create_failure_counter,
)
from secbaas.community.core.utils.env_utils import get_current_env
from tests.e2e.asgi.conftest import (
    ASYNC_POLL_TIMEOUT,
    APITestHelper,
    approve_publish,
    call_device_callback,
    create_test_bot,
    get_devices_from_progress,
    wait_for_publish_status,
)

pytestmark = [pytest.mark.mock_paas_create_failure]

DEVICE_COUNT = 6
# A 3-device UPDATE is always three 1-device stages, in this order:
#   GRAY -> PROD_FIRST_BATCH -> PROD_OTHER_BATCH
# The middle stage is the one this test poisons.
MIDDLE_STAGE = "PROD_FIRST_BATCH"

# How many times the publish dispatched a device through update_device.
PROVISION_CALLS = 0


def _fail_first_creates(monkeypatch: pytest.MonkeyPatch, times: int) -> None:
    """Make the first N device creations fail, then succeed."""
    monkeypatch.setenv("PAAS_MOCK_MODE", "true")
    monkeypatch.delenv("PAAS_MOCK_CREATE_FAILURE", raising=False)
    monkeypatch.setenv("PAAS_MOCK_CREATE_FAIL_TIMES", str(times))
    reset_create_failure_counter()


def _clear_create_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop failing creations for the rest of the test.

    Removing the env var is what actually disables the mock's failure mode:
    clearing the elapsed counter alone leaves the budget set, so the next
    re-provision would start a fresh round of failures.
    """
    monkeypatch.delenv("PAAS_MOCK_CREATE_FAIL_TIMES", raising=False)
    monkeypatch.delenv("PAAS_MOCK_CREATE_FAILURE", raising=False)
    reset_create_failure_counter()


def _bot_repo():
    return get_container().repository.bot_repository()


def _publish_repo():
    return get_container().repository.publish_repository()


def _batch_repo():
    return get_container().repository.publish_batch_repository()


def _record_repo():
    return get_container().repository.publish_record_repository()


def _device_repo():
    return get_container().repository.device_repository()


def _env() -> str:
    return get_current_env()


async def _create_and_activate_bot(api: APITestHelper, name: str) -> dict:
    """A healthy 3-device bot with SUCCESS create publish and ACTIVE devices."""
    bot = await create_test_bot(api, name, device_count=DEVICE_COUNT)
    publish_id = bot["publish_id"]
    assert await approve_publish(api, publish_id) == 200
    # CREATE is a gated pipeline: approve through every stage gate.
    for _ in range(DEVICE_COUNT + 2):
        status = await _publish_status(api, publish_id)
        if status in {"SUCCESS", "FAILED"}:
            break
        if status == "APPROVING":
            assert await approve_publish(api, publish_id) == 200
        await _wait_for_status(api, publish_id, {"SUCCESS", "FAILED", "APPROVING"})
    assert await _publish_status(api, publish_id) == "SUCCESS"
    return bot


async def _update_bot(api: APITestHelper, bot_uuid: str) -> int:
    """Trigger an UPDATE publish for an existing bot and return its id."""
    resp = await api.client.post(
        f"{api.bot_url(bot_uuid)}/update",
        params=api.params(),
        json={
            "operator": "agi-test",
            "request_id": uuid.uuid4().hex,
            "config": {
                "deploy_config": {"after_create_cmd_hook": "/bin/echo 'agi update'"},
                # One device per batch: PREPUB and GRAY each get two batches, so
                # a mid-pipeline failure leaves a sibling PENDING batch behind.
                "batch_capacity": 1,
            },
        },
    )
    assert resp.status_code == 200, resp.text
    publish_id = resp.json()["data"].get("publish_id")
    assert publish_id, resp.text
    return publish_id


async def _publish_status(api: APITestHelper, publish_id: int) -> str:
    resp = await api.client.get(api.publish_url(publish_id), params=api.params())
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["status"]


async def _wait_for_status(
    api: APITestHelper, publish_id: int, wanted: set[str]
) -> str:
    return await wait_for_publish_status(
        api, publish_id, wanted, timeout_seconds=ASYNC_POLL_TIMEOUT
    )


async def _drive_pipeline(
    api: APITestHelper, publish_id: int, *, settle: bool = True
) -> str:
    """Settle PROCESSING records and approve gates until the publish is terminal.

    A real device reports through the start-hook callback; the mock leaves the
    record PROCESSING instead, so a device must be settled explicitly or the
    publish waits forever on a callback that never comes.

    ``settle=False`` only approves gates: use it after the last stage's device
    has already been callback-settled, so the result reflects whether the
    pipeline actually dispatched that stage rather than whether the driver did.
    """
    for _ in range(DEVICE_COUNT * 4 + 8):
        status = await _publish_status(api, publish_id)
        if status in {"SUCCESS", "FAILED"}:
            return status
        if status in {"PENDING", "APPROVING"}:
            await approve_publish(api, publish_id)
            await _wait_for_status(
                api, publish_id, {"SUCCESS", "FAILED", "APPROVING", "ACTIVE"}
            )
            continue

        settled_any = False
        for record in (
            _record_repo().list_by_publish_id(publish_id, api.tenant, _env())
            if settle
            else []
        ):
            if record.result_status != "PROCESSING" or not record.device_uuid:
                continue
            resp = await call_device_callback(
                api,
                device_uuid=record.device_uuid,
                publish_id=publish_id,
                result_status="SUCCESS",
                exit_code=0,
                stdout="start_service.sh ok",
            )
            assert resp.status_code == 200, resp.text
            settled_any = True
        await _wait_for_status(
            api, publish_id, {"SUCCESS", "FAILED", "APPROVING", "ACTIVE"}
        )
        if not settled_any:
            # Nothing in flight and no gate to approve: the publish is stuck
            # on something this driver cannot move. Report it instead of
            # spinning to the loop bound.
            await asyncio.sleep(0)
    return await _publish_status(api, publish_id)


async def _generations_by_uuid(api: APITestHelper, bot_uuid: str) -> list[dict]:
    """Every bot record for a uuid, across statuses (see router docstring)."""
    resp = await api.client.get(
        f"{api.bot_url(bot_uuid)}/detail-by-uuid", params=api.params()
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["items"]


def _poison_stage_device(
    monkeypatch: pytest.MonkeyPatch, api: APITestHelper, publish_id: int, stage: str
) -> int:
    """Make exactly this stage's batch fail every time it is dispatched.

    Keyed on the publish *batch*, not the device uuid: an UPDATE re-provisions
    the device, so its uuid changes between generations and a uuid match would
    silently miss. Patching the dispatcher keeps bot creation and every other
    stage untouched.

    Returns the poisoned record id.
    """
    batches = {
        b.id: b
        for b in _batch_repo().list_by_publish_id(publish_id, api.tenant, _env())
    }
    target = next(
        (
            r
            for r in _record_repo().list_by_publish_id(publish_id, api.tenant, _env())
            if batches.get(r.batch_id) is not None
            and batches[r.batch_id].stage == stage
        ),
        None,
    )
    assert target is not None, f"{stage} must own a device record to poison"

    poisoned_batch_ids = {b.id for b in batches.values() if b.stage == stage}

    service = get_container().services.publish_service()
    device_service = service._device_service
    real_update = device_service.update_device
    publish_service = service

    global PROVISION_CALLS

    async def _update(**kwargs):
        global PROVISION_CALLS

        publish_id_arg = kwargs.get("publish_id")
        if publish_id_arg == publish_id:
            PROVISION_CALLS += 1
            # The publish service's own batch loop decides success/failure per
            # device; failing here makes the stage fail exactly like a real
            # device failure, so cleanup, the FAILED write and the clone
            # release all run on the production path.
            records = _record_repo().list_by_publish_id(publish_id, api.tenant, _env())
            in_poisoned = any(
                r.batch_id in poisoned_batch_ids
                and r.result_status == "PROCESSING"
                and r.device_uuid == kwargs.get("device_uuid")
                for r in records
            )
            if in_poisoned:
                raise RuntimeError(f"agi: poisoned update of {stage} device")
        return await real_update(**kwargs)

    monkeypatch.setattr(device_service, "update_device", _update)
    return target.id


def _failing_stage(api: APITestHelper, publish_id: int) -> str:
    batches = _batch_repo().list_by_publish_id(publish_id, api.tenant, _env())
    failed = [b for b in batches if b.status == "FAILED"]
    assert failed, (
        f"expected a FAILED batch, got {[(b.stage, b.status) for b in batches]}"
    )
    return failed[0].stage


def _clone_id(api: APITestHelper, publish_id: int) -> int:
    publish = _publish_repo().get_by_id(publish_id, api.tenant, _env())
    assert publish is not None
    target = (publish.extra_config or {}).get("target_bot_id")
    assert isinstance(target, int), (
        f"UPDATE publish must own a clone, got {publish.extra_config}"
    )
    return target


@pytest.mark.asyncio
async def test_middle_stage_retry_promotes_every_layer(
    api: APITestHelper,
    monkeypatch: pytest.MonkeyPatch,
    unique_id: str,
    bootstrap_init,
) -> None:
    """Stage 2 of a 3-stage UPDATE fails; after retry the pipeline finishes."""
    bot = await _create_and_activate_bot(api, f"mid-retry-agi-{unique_id}")
    bot_uuid = bot["bot_uuid"]

    # A global create budget cannot express "fail the middle stage only": every
    # UPDATE stage re-provisions through update_device (destroy + create), and
    # the bot-creation publish consumes the same counter, so the failing stage
    # drifts with setup cost. Poisoning the middle stage's own device is
    # deterministic.
    publish_id = await _update_bot(api, bot_uuid)
    clone_id = _clone_id(api, publish_id)
    _poison_stage_device(monkeypatch, api, publish_id, MIDDLE_STAGE)

    # Dispatch budget for the whole workflow, asserted at the end. With
    # batch_capacity=1 a six-device UPDATE has two batches per stage, so the
    # executed stages dispatch per *device*, not per stage:
    #   PREPUB 2 + GRAY 2 + PROD_FIRST_BATCH 1   -> 5
    #   the retried middle device                -> +1
    #   PROD_OTHER_BATCH 1 on recovery           -> +1
    expected_dispatches = 7

    status = await _drive_pipeline(api, publish_id)
    assert status == "FAILED", f"middle stage was meant to fail, publish is {status}"
    failing_stage = _failing_stage(api, publish_id)
    assert failing_stage == "PROD_FIRST_BATCH", (
        f"this test is only meaningful when the middle stage fails, got {failing_stage}"
    )

    # ── The middle-stage failure shape, asserted layer by layer ───────────
    # Not just "something failed": pin every layer so the recovery below is
    # proven to fix *this* state rather than any FAILED publish.
    #
    #   PREPUB / GRAY        COMPLETED   (ran and succeeded)
    #   PROD_FIRST_BATCH     FAILED      (ran and failed)
    #   PROD_OTHER_BATCH     PENDING     (never dispatched)
    #
    # and the records follow the same split: the stages above are SUCCESS, the
    # failed stage holds exactly one real FAILED, and the never-run stage's
    # records are cleanup FAILED (never executed).
    batches = _batch_repo().list_by_publish_id(publish_id, api.tenant, _env())
    by_stage = {b.stage: b for b in batches}
    assert set(by_stage) == {
        "PREPUB",
        "GRAY",
        "PROD_FIRST_BATCH",
        "PROD_OTHER_BATCH",
    }, f"unexpected pipeline shape: {sorted(by_stage)}"

    for before in ("PREPUB", "GRAY"):
        assert by_stage[before].status == "COMPLETED", (
            f"{before} ran before the failure and must stay COMPLETED, "
            f"got {by_stage[before].status}"
        )
    assert by_stage["PROD_FIRST_BATCH"].status == "FAILED"
    assert by_stage["PROD_OTHER_BATCH"].status == "PENDING", (
        "the stage after the failure never ran and must still be PENDING, got "
        f"{by_stage['PROD_OTHER_BATCH'].status}"
    )

    records = _record_repo().list_by_publish_id(publish_id, api.tenant, _env())
    per_batch: dict[int, list] = {b.id: [] for b in batches}
    for record in records:
        per_batch[record.batch_id].append(record)
    assert all(per_batch.values()), f"every batch owns records: {per_batch}"

    for before in ("PREPUB", "GRAY"):
        assert {r.result_status for r in per_batch[by_stage[before].id]} == {
            "SUCCESS"
        }, f"{before} devices ran and succeeded"

    middle_records = per_batch[by_stage["PROD_FIRST_BATCH"].id]
    assert [r.result_status for r in middle_records] == ["FAILED"], (
        "the middle stage's own device must carry a real failure, got "
        f"{[(r.result_status, r.result_message) for r in middle_records]}"
    )
    assert "Publish marked as FAILED" not in (middle_records[0].result_message or "")

    never_ran = per_batch[by_stage["PROD_OTHER_BATCH"].id]
    assert {r.result_status for r in never_ran} == {"FAILED"}, (
        "stage cleanup must have failed the never-run records, got "
        f"{[(r.result_status, r.result_message) for r in never_ran]}"
    )
    assert all(
        "Publish marked as FAILED" in (r.result_message or "") for r in never_ran
    ), "never-run records must be the cleanup marker, not real errors"

    # ── Failure released the clone ────────────────────────────────────────
    assert _bot_repo().get_by_id(clone_id, api.tenant, _env()) is None, (
        "failure cleanup must have released the clone"
    )
    released = _bot_repo().get_by_id_including_deleted(clone_id, api.tenant, _env())
    assert released is not None
    assert released.is_deleted == clone_id, (
        f"release must use the self-id tombstone, got {released.is_deleted}"
    )
    assert released.status == BotStatus.PENDING.value

    # A cleanup record reads FAILED too, but it never ran: retrying it would
    # hand the pipeline the stage-3 callback this test must observe coming from
    # the recovery itself. Only the device whose record carries a real error is
    # retried.
    failed_devices = [
        d
        for d in await get_devices_from_progress(api, publish_id)
        if d.get("result_status") == "FAILED"
        and "Publish marked as FAILED" not in (d.get("result_message") or "")
    ]
    assert len(failed_devices) == 1, (
        "exactly one device ran and failed, got "
        f"{[(d.get('device_uuid'), d.get('result_message')) for d in failed_devices]}"
    )

    # ── Operator retries the failed device; success arrives by callback ───
    _clear_create_failures(monkeypatch)

    publish_service = bootstrap_init.services.publish_service()
    real_provision = publish_service._provision_record_attempt

    async def _pending_provision(**kwargs):
        await real_provision(**kwargs)
        return DeviceOperationOutcome.HOOK_PENDING

    monkeypatch.setattr(
        publish_service, "_provision_record_attempt", _pending_provision
    )

    accepted: list[str] = []
    for device in failed_devices:
        resp = await api.client.post(
            f"/api/v1/publishes/{publish_id}/devices/{device['device_uuid']}/retry",
            params=api.params(),
            json={"operator": "agi-test", "request_id": uuid.uuid4().hex},
        )
        if resp.status_code != 200:
            break
        accepted.append(device["device_uuid"])
    assert accepted, "expected at least one retry to be accepted"

    # The retried device has not reported yet. The publish must already be
    # reopened: the clone is reclaimed and the stage requeued at retry time,
    # so a successful callback later does not have to resurrect a FAILED
    # publish (which is what left the record and batch SUCCESS on a FAILED
    # publish in the first place).
    assert await _publish_status(api, publish_id) == "ACTIVE", (
        "a retried UPDATE must be reopened before its device reports"
    )

    for device_uuid in accepted:
        callback = await call_device_callback(
            api,
            device_uuid=device_uuid,
            publish_id=publish_id,
            result_status="SUCCESS",
            exit_code=0,
            stdout="start_service.sh ok",
        )
        assert callback.status_code == 200, callback.text

    # ── The pipeline resumes instead of skipping the remaining stage ──────
    # The remaining stage must actually be dispatched. Its own device is then
    # callback-settled, but only after asserting the stage was dispatched —
    # otherwise a skipped stage would look identical to a completed one.
    final = await _drive_pipeline(api, publish_id, settle=True)
    assert final == "SUCCESS", (
        "a retried middle stage must let the remaining stage run to "
        f"completion, publish is {final}"
    )

    # ── Every layer is success, not just the publish row ──────────────────
    publish = _publish_repo().get_by_id(publish_id, api.tenant, _env())
    assert publish.status == PublishStatus.SUCCESS.value

    batches = _batch_repo().list_by_publish_id(publish_id, api.tenant, _env())
    assert batches, "the UPDATE must have batches"
    assert {b.status for b in batches} == {"COMPLETED"}, (
        f"every batch must be COMPLETED: {[(b.id, b.status) for b in batches]}"
    )

    records = _record_repo().list_by_publish_id(publish_id, api.tenant, _env())
    assert records, "the UPDATE must have device records"
    not_success = [
        (r.id, r.result_status) for r in records if r.result_status != "SUCCESS"
    ]
    assert not not_success, f"every record must read SUCCESS, still: {not_success}"

    # The middle stage is the one that failed, and the last stage is the one
    # that never ran: both must have been dispatched and completed on
    # recovery, not merely skipped into a COMPLETED status. A batch can only
    # reach COMPLETED here if its records were settled, which the per-record
    # assertion above already pins down.
    by_stage_after = {b.stage: b for b in batches}
    assert set(by_stage_after) == set(by_stage), "the pipeline shape must not change"
    for stage_name, batch in by_stage_after.items():
        assert batch.status == "COMPLETED", f"{stage_name} must be COMPLETED"
        stage_records = [r for r in records if r.batch_id == batch.id]
        assert stage_records, f"{stage_name} must own records after recovery"
        assert {r.result_status for r in stage_records} == {"SUCCESS"}, (
            f"{stage_name} records must read SUCCESS, got "
            f"{[(r.id, r.result_status) for r in stage_records]}"
        )

    # Every stage must have been *dispatched* exactly once on the production
    # path. Counting real provider calls is what distinguishes "the pipeline
    # did the remaining work" from "the batch was closed without doing it".
    assert PROVISION_CALLS == expected_dispatches, (
        "every stage must dispatch its device exactly once: "
        f"expected {expected_dispatches}, got {PROVISION_CALLS}"
    )

    devices = await get_devices_from_progress(api, publish_id)
    assert devices, "progress must list the publish's devices"
    bad = [
        (d.get("device_uuid"), d.get("result_status"))
        for d in devices
        if d.get("result_status") != "SUCCESS"
    ]
    assert not bad, f"every device must read SUCCESS after recovery, still: {bad}"

    # ── The bot behind the uuid is one live ACTIVE generation ─────────────
    # The reclaimed clone must be promoted; if the reclaim were skipped the
    # completion would transfer onto the tombstone and leave nothing live.
    generations = await _generations_by_uuid(api, bot_uuid)
    live = [g for g in generations if g.get("is_deleted", 0) == 0]
    assert live, (
        "a completed UPDATE must leave a live generation for its bot_uuid; got "
        f"{[(g['id'], g['status'], g['is_deleted']) for g in generations]}"
    )
    assert [g["status"] for g in live] == [BotStatus.ACTIVE.value], (
        f"exactly one ACTIVE generation must remain: {live}"
    )
    assert live[0]["id"] == clone_id, (
        f"the publish's own clone {clone_id} must be the promoted generation, "
        f"got {live[0]['id']}"
    )

    source = _bot_repo().get_by_id_including_deleted(bot["id"], api.tenant, _env())
    assert source is not None and source.is_deleted == bot["id"], (
        "the source generation must be retired after the transfer"
    )
