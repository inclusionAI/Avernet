"""Verify progress to durable bundle backfill."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agentclaw.community.core.acli_clis.bundle_packer import CliBundlePackResult
from agentclaw.community.core.acli_clis.bundle_state import MARKET_CLI_PLATFORM
from agentclaw.community.core.repository.cli_bundle_types import CliBundleRecord
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.publish_flow.verify_cli_bundle import (
    VerifyCliBundleTask,
)
from tests.community.core.service_bot.services.test_publish_flow_service import (
    _arca_router,
    _make_publish_record,
    _pf,
)


@pytest.mark.parametrize("pack_status", ["packed", "failed"])
def test_verify_progress_enqueues_backfill_without_waiting_for_pack(pack_status):
    record = _make_publish_record(
        id=23,
        status=PublishStatus.VALIDATE_PUB,
        ext={
            "binding": {"verify": 300},
            "publish": {"verify": 123},
            "managed_cli": {
                "schema_version": 1,
                "platform_key": MARKET_CLI_PLATFORM,
                "frozen_cli_codes": ["demo-cli"],
                "bundle_sha256": None,
            },
        },
    )
    queue, publishes, bindings, packer = (Mock() for _ in range(4))
    publish_service, build_service, baas_service, bots = (Mock() for _ in range(4))
    publish_service.get_publish_by_id.return_value = record

    def transition(*, target_status, ext, **kwargs):
        record.status = target_status
        record.ext = ext
        return record

    publish_service.update_publish_status_with_ext.side_effect = transition
    flow = _pf(
        publish_service,
        build_service,
        baas_service,
        bots,
        _arca_router(build_service),
        task_queue_service=queue,
    )
    flow.get_baas_publish_progress = Mock(return_value={"status": "SUCCESS"})
    flow._activate_binding = Mock()
    flow._refresh_provider_mcp_after_success = Mock()

    result = flow.advance_publish_progress(23)

    assert result.status == PublishStatus.VALIDATING
    assert record.status == PublishStatus.VALIDATING
    packer.pack_for_publish.assert_not_called()
    _, payload, _ = queue.enqueue.call_args.args

    publishes.get_by_id.return_value = record
    bindings.get_by_id.return_value = SimpleNamespace(
        device_id="verify-runtime", status="ACTIVE"
    )
    bundle = CliBundleRecord(
        "default",
        "dev",
        record.source_bot_pk,
        "verify",
        MARKET_CLI_PLATFORM,
        "a" * 64,
        "bundle-key",
        "gzip",
        128,
        ("demo-cli",),
    )
    packer.pack_for_publish.return_value = CliBundlePackResult(
        pack_status,
        bundle if pack_status == "packed" else None,
    )
    VerifyCliBundleTask(publishes, bindings, packer).handle(payload)

    assert packer.pack_for_publish.call_args.kwargs["bot_uuid"] == "verify-runtime"
    assert record.status == PublishStatus.VALIDATING
    if pack_status == "packed":
        update = publishes.compare_and_set_ext.call_args.kwargs
        assert update["expected_ext"] == record.ext
        metadata = update["ext"]["managed_cli"]
        assert metadata["bundled_from_stage"] == "VERIFY"
        assert metadata["bundle_sha256"] == "a" * 64
        assert metadata["frozen_cli_codes"] == ["demo-cli"]
    else:
        publishes.compare_and_set_ext.assert_not_called()
