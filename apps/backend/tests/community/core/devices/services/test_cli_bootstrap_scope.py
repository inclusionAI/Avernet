"""CLI scope bootstrap reconcile failure must keep its actionable reason.

A refusal from the passport side (for example a non-NORMAL owner user) used to
surface as the bare "CLI passport scope reconciliation failed" — the device
bootstrap API answered a generic 500 whose message carried no reason, and the
ERROR log said only the exception type. The wrap must keep the generic prefix
for existing consumers while appending the failure's type and message, which
are error-code/text only by construction and never secrets.
"""

import logging

import pytest

from agentclaw.community.core.devices.errors import DeviceServiceError
from agentclaw.community.core.devices.services.cli_bootstrap import (
    reconcile_cli_bootstrap_scope,
)


class _ExplodingReconciler:
    def reconcile(self, *, bot):
        raise RuntimeError("TCAuth UPDATE_FAILED: upstream refused the grant")


class _Scope:
    cli_codes = ("dataphin",)
    default_cli_codes = ("dataphin",)
    manifest_version = "v-test"
    manifest_digest = "d" * 64


class _FlatScope:
    cli_codes = ("dataphin",)
    manifest_version = "v-test"
    manifest_digest = "d" * 64


class _ReturningReconciler:
    def __init__(self, scope) -> None:
        self._scope = scope

    def reconcile(self, *, bot):
        return self._scope


def _run(reconciler, caplog):
    with caplog.at_level(logging.ERROR, logger="any"):
        return reconcile_cli_bootstrap_scope(
            reconciler,
            bot={"bot_id": "bot-1"},
            device_id="DEVICE-1",
            bot_id="bot-1",
            logger=logging.getLogger("any"),
        )


def test_reconcile_failure_message_carries_cause(caplog):
    with pytest.raises(DeviceServiceError) as excinfo:
        _run(_ExplodingReconciler(), caplog)

    message = str(excinfo.value)
    assert message.startswith("CLI passport scope reconciliation failed")
    assert "RuntimeError" in message
    assert "TCAuth UPDATE_FAILED: upstream refused the grant" in message
    assert any(
        "cli_passport_reconcile_failed" in record.message for record in caplog.records
    )


def test_reconcile_success_returns_non_sensitive_metadata(caplog):
    scope = _run(_ReturningReconciler(_Scope()), caplog)

    assert scope == {
        "cli_manifest_version": "v-test",
        "cli_manifest_digest": "d" * 64,
        "cli_codes": ["dataphin"],
    }
    assert not any(
        "cli_passport_reconcile_failed" in record.message for record in caplog.records
    )


def test_reconcile_success_without_defaults_uses_cli_codes(caplog):
    assert _run(_ReturningReconciler(_FlatScope()), caplog)["cli_codes"] == ["dataphin"]


def test_absent_reconciler_returns_empty_metadata(caplog):
    assert _run(None, caplog) == {}
