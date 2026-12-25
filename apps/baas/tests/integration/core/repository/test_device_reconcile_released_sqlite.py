"""Integration tests for stale-ACTIVE device reconciliation against real SQLite.

Exercises the compare-and-set ``ACTIVE -> RELEASED`` transition of
``try_mark_released_if_active_by_provider_device_id`` on a real ORM engine
(column comparisons must be executed, not mocked). Protocol-only surface:
no concrete repository class referenced in test code.
"""

import uuid

import pytest

from secbaas.community.core.repository.device._protocol import DeviceRepository
from secbaas.community.core.utils.env_utils import get_current_env

pytestmark = pytest.mark.integration

TEST_ENV = get_current_env()
TEST_TENANT = "test_tenant"


def _insert_device(
    device_repository: DeviceRepository,
    *,
    status: str,
    provider_type: str,
    provider_device_id: str,
) -> int:
    return device_repository.insert_device(
        device_uuid=f"DEVICE-{uuid.uuid4().hex}",
        tenant=TEST_TENANT,
        env=TEST_ENV,
        domain="default",
        creator="tester",
        modifier="tester",
        status=status,
        provider_type=provider_type,
        provider_device_id=provider_device_id,
        provider_device_props=None,
        extra_config=None,
    )


class TestTryMarkReleasedIfActiveByProviderDeviceId:
    def test_reconciles_active_arca_row_only(self, device_repository):
        active_id = _insert_device(
            device_repository,
            status="ACTIVE",
            provider_type="ARCA",
            provider_device_id="ARCA-SANDBOX-reconcile-active",
        )
        failed_id = _insert_device(
            device_repository,
            status="FAILED",
            provider_type="ARCA",
            provider_device_id="ARCA-SANDBOX-reconcile-failed",
        )
        sigma_id = _insert_device(
            device_repository,
            status="ACTIVE",
            provider_type="SIGMA",
            provider_device_id="ARCA-SANDBOX-reconcile-sigma",
        )

        marked = device_repository.try_mark_released_if_active_by_provider_device_id(
            provider_device_id="ARCA-SANDBOX-reconcile-active",
            modifier="system",
            err_msg="provider confirmed sandbox destroyed; status reconciled ACTIVE -> RELEASED after DEVICE_NOT_FOUND on outbound operation rule update",
        )

        assert marked == 1
        active_row = device_repository.get_by_id(active_id, TEST_TENANT, TEST_ENV)
        assert active_row is not None
        assert active_row.status == "RELEASED"
        assert active_row.modifier == "system"
        assert "status reconciled ACTIVE -> RELEASED" in (active_row.err_msg or "")

        failed_row = device_repository.get_by_id(failed_id, TEST_TENANT, TEST_ENV)
        assert failed_row is not None
        assert failed_row.status == "FAILED"

        sigma_row = device_repository.get_by_id(sigma_id, TEST_TENANT, TEST_ENV)
        assert sigma_row is not None
        assert sigma_row.status == "ACTIVE"

    def test_is_idempotent_after_reconcile(self, device_repository):
        _insert_device(
            device_repository,
            status="ACTIVE",
            provider_type="ARCA",
            provider_device_id="ARCA-SANDBOX-reconcile-idempotent",
        )

        first = device_repository.try_mark_released_if_active_by_provider_device_id(
            provider_device_id="ARCA-SANDBOX-reconcile-idempotent",
            modifier="system",
            err_msg="reconciled once",
        )

        second = device_repository.try_mark_released_if_active_by_provider_device_id(
            provider_device_id="ARCA-SANDBOX-reconcile-idempotent",
            modifier="system",
            err_msg="reconciled twice",
        )

        assert first == 1
        assert second == 0

    def test_missing_row_returns_zero(self, device_repository):
        marked = device_repository.try_mark_released_if_active_by_provider_device_id(
            provider_device_id="ARCA-SANDBOX-never-inserted",
            modifier="system",
            err_msg="no row to flip",
        )

        assert marked == 0

    def test_non_active_statuses_are_never_flipped(self, device_repository):
        for status in ("PENDING", "UPDATING", "STOPPED", "OFFLINE", "RELEASED"):
            _insert_device(
                device_repository,
                status=status,
                provider_type="ARCA",
                provider_device_id=f"ARCA-SANDBOX-reconcile-{status}",
            )

            marked = (
                device_repository.try_mark_released_if_active_by_provider_device_id(
                    provider_device_id=f"ARCA-SANDBOX-reconcile-{status}",
                    modifier="system",
                    err_msg="must not flip",
                )
            )

            assert marked == 0, f"status {status} must not be reconciled"
