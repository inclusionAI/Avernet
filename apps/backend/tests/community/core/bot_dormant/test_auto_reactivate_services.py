"""Unit tests for the auto-reactivate policy, whitelist and orchestration helper.

These cover the CR-rework additions so the changed-line coverage gate stays
green: the policy reads safe defaults from ``ac_common_config``, the whitelist
CRUD round-trips against SQLite, and the orchestration helper's guard branches
do not raise into the recycle path.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from agentclaw.community.core.bot_dormant.auto_reactivate import (
    try_auto_reactivate,
)
from agentclaw.community.core.bot_dormant.auto_reactivate_policy import (
    AutoReactivatePolicyService,
)
from agentclaw.community.core.bot_dormant.auto_reactivate_whitelist import (
    AutoReactivateWhitelistService,
)
from agentclaw.community.core.bot_dormant.candidates import Candidate
from agentclaw.community.plugin_api.database import DatabasePlugin


def _policy_service(value=None, *, enable="1", side_effect=None):
    common_config = MagicMock()
    if side_effect is not None:
        common_config.get_config.side_effect = side_effect
    elif value is None and enable is None:
        common_config.get_config.return_value = None
    else:
        common_config.get_config.return_value = {
            "enable": enable,
            "param_value": value,
        }
    return AutoReactivatePolicyService(common_config)


@pytest.mark.unit
def test_missing_policy_uses_safe_defaults():
    svc = _policy_service(enable=None)
    with patch(
        "agentclaw.community.core.bot_dormant.auto_reactivate_policy.get_current_env",
        return_value="prod",
    ):
        policy = svc.get_policy()
        assert svc.auto_reactivate_enabled() is False
        assert svc.dry_run() is True

    assert policy.auto_reactivate_enabled is False
    assert policy.dry_run is True
    assert policy.source == "fallback_missing"
    assert policy.env == "prod"


@pytest.mark.unit
def test_policy_read_error_uses_fallback_error():
    svc = _policy_service(side_effect=RuntimeError("db unavailable"))
    with patch(
        "agentclaw.community.core.bot_dormant.auto_reactivate_policy.get_current_env",
        return_value="pre",
    ):
        policy = svc.get_policy()

    assert policy.auto_reactivate_enabled is False
    assert policy.dry_run is True
    assert policy.source == "fallback_error"


@pytest.mark.unit
def test_disabled_policy_row_keeps_auto_reactivate_off():
    svc = _policy_service(
        {"auto_reactivate_enabled": True, "dry_run": False}, enable="0"
    )
    with patch(
        "agentclaw.community.core.bot_dormant.auto_reactivate_policy.get_current_env",
        return_value="prod",
    ):
        policy = svc.get_policy()

    assert policy.auto_reactivate_enabled is False
    assert policy.dry_run is True
    assert policy.source == "common_config_disabled"


@pytest.mark.unit
def test_enabled_policy_row_parses_flags():
    svc = _policy_service(
        {"auto_reactivate_enabled": "true", "dry_run": "0"},
        enable="1",
    )
    with patch(
        "agentclaw.community.core.bot_dormant.auto_reactivate_policy.get_current_env",
        return_value="pre",
    ):
        policy = svc.get_policy()
        enabled = svc.auto_reactivate_enabled()
        dry = svc.dry_run()

    assert policy.auto_reactivate_enabled is True
    assert policy.dry_run is False
    assert policy.source == "common_config"
    assert policy.env == "pre"
    assert enabled is True
    assert dry is False


@pytest.mark.unit
def test_invalid_policy_param_value_uses_fallback():
    svc = _policy_service("not-a-dict")
    with patch(
        "agentclaw.community.core.bot_dormant.auto_reactivate_policy.get_current_env",
        return_value="prod",
    ):
        policy = svc.get_policy()

    assert policy.auto_reactivate_enabled is False
    assert policy.dry_run is True
    assert policy.source == "fallback_invalid"


@pytest.mark.unit
def test_policy_as_bool_accepts_supported_shapes():
    assert AutoReactivatePolicyService._as_bool(None, default=True) is True
    assert AutoReactivatePolicyService._as_bool(True, default=False) is True
    assert AutoReactivatePolicyService._as_bool(0, default=True) is False
    assert AutoReactivatePolicyService._as_bool(3, default=False) is True
    assert AutoReactivatePolicyService._as_bool(" YES ", default=False) is True
    assert AutoReactivatePolicyService._as_bool("off", default=True) is False
    assert AutoReactivatePolicyService._as_bool(object(), default=True) is True


@pytest.mark.integration
def test_whitelist_crud_roundtrip(world):
    db = world.get(DatabasePlugin)
    svc = AutoReactivateWhitelistService(db)

    assert svc.is_enabled(bot_id="bot_wl", owner_id="owner_wl") is False
    assert svc.add(bot_id="bot_wl", owner_id="owner_wl") is True
    assert svc.is_enabled(bot_id="bot_wl", owner_id="owner_wl") is True
    # Duplicate add hits the unique constraint and is skipped.
    assert svc.add(bot_id="bot_wl", owner_id="owner_wl") is False

    entries = svc.list_all()
    assert len(entries) == 1
    assert entries[0]["bot_id"] == "bot_wl"
    assert entries[0]["owner_id"] == "owner_wl"
    assert entries[0]["gmt_create"] is not None

    assert svc.remove(bot_id="bot_wl", owner_id="owner_wl") is True
    assert svc.is_enabled(bot_id="bot_wl", owner_id="owner_wl") is False
    assert svc.remove(bot_id="bot_wl", owner_id="owner_wl") is False


def _candidate() -> Candidate:
    return Candidate(
        bot_id="bot_auto_unit",
        entity_id="789",
        owner_id="owner_auto_unit",
        bot_name="Auto Unit Bot",
        gmt_create=None,
    )


@pytest.mark.unit
def test_try_auto_reactivate_without_whitelist_returns():
    policy = MagicMock()
    policy.auto_reactivate_enabled.return_value = True
    policy.dry_run.return_value = False

    try_auto_reactivate(
        MagicMock(), _candidate(), "run-1", False,
        policy=policy,
        whitelist=None,
        activate_service=MagicMock(),
        write_audit=MagicMock(),
    )


@pytest.mark.unit
def test_try_auto_reactivate_without_activate_service_skips():
    policy = MagicMock()
    policy.auto_reactivate_enabled.return_value = True
    policy.dry_run.return_value = False
    whitelist = MagicMock()
    whitelist.is_enabled.return_value = True
    write_audit = MagicMock()

    try_auto_reactivate(
        MagicMock(), _candidate(), "run-2", False,
        policy=policy,
        whitelist=whitelist,
        activate_service=None,
        write_audit=write_audit,
    )

    write_audit.assert_not_called()


@pytest.mark.unit
def test_try_auto_reactivate_swallows_audit_failure():
    policy = MagicMock()
    policy.auto_reactivate_enabled.return_value = True
    policy.dry_run.return_value = False
    whitelist = MagicMock()
    whitelist.is_enabled.return_value = True
    activate_service = MagicMock()
    activate_service.activate.side_effect = RuntimeError("activation failed")
    write_audit = MagicMock(side_effect=RuntimeError("audit failed"))

    # The helper must not raise into the recycle path even when both the
    # activation and the failure audit blow up.
    try_auto_reactivate(
        MagicMock(), _candidate(), "run-3", False,
        policy=policy,
        whitelist=whitelist,
        activate_service=activate_service,
        write_audit=write_audit,
    )

    activate_service.activate.assert_called_once()
    write_audit.assert_called()
