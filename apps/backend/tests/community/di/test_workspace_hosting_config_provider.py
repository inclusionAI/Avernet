"""Unit test for the neutral ConfigModule.workspace_hosting provider (B8 review).

WorkspaceHostingConfig (formerly the corp DimaConfig) is neutral now — a generic
coding-workspace hosting backend config (corp values via the ``dima`` yaml block,
like BaasConfig). The provider is non-strict: it defaults when the block is
absent, so a community boot (no ``dima`` block, client unbound) constructs cleanly.
"""
from __future__ import annotations

from agentclaw.community.di.modules import config_module
from agentclaw.community.di.modules.config_module import ConfigModule


def _wh(monkeypatch, user_config: dict):
    monkeypatch.setattr(config_module, "_user_config", lambda: dict(user_config))
    return ConfigModule().workspace_hosting()


def test_reads_dima_block(monkeypatch):
    out = _wh(
        monkeypatch,
        {
            "dima": {
                "base_url": "https://devapi",
                "access_key": "ak",
                "access_secret": "sk",
                "tenant": "t",
                "timeout": 5,
            }
        },
    )
    assert out.base_url == "https://devapi"
    assert out.access_key == "ak"
    assert out.access_secret == "sk"
    assert out.tenant == "t"
    assert out.timeout == 5


def test_reads_staff_info_timeout_override(monkeypatch):
    """``dima.staff_info_timeout`` 覆盖 staff-info 辅助查询的专用短超时。"""
    out = _wh(
        monkeypatch,
        {"dima": {"base_url": "https://devapi", "staff_info_timeout": 2.5}},
    )
    assert out.staff_info_timeout == 2.5


def test_staff_info_timeout_defaults_when_absent(monkeypatch):
    """块中未配置时 staff-info 超时落到中性默认 5.0s（而非主 API 的 timeout）。"""
    out = _wh(monkeypatch, {"dima": {"base_url": "https://devapi"}})
    assert out.staff_info_timeout == 5.0


# ── test/singlebox column provider (TestAppServicesModule) ─────────────────────


def _test_profile_user_config(monkeypatch, user_config: dict):
    """Point the test-profile provider at a stubbed ``sofa_config``."""
    from types import SimpleNamespace

    from agentclaw.community.core.config import sofa as sofa_module

    monkeypatch.setattr(
        sofa_module, "sofa_config", SimpleNamespace(user_config=dict(user_config))
    )
    from agentclaw.community.di.modules.infrastructure.test.app_services import (
        TestAppServicesModule,
    )

    return TestAppServicesModule().workspace_hosting_config()


def test_test_profile_forwards_staff_info_timeout(monkeypatch):
    """test/singlebox 列同样转发 ``dima.staff_info_timeout``（overlay 调优不被静默忽略）。"""
    out = _test_profile_user_config(
        monkeypatch,
        {
            "dima": {
                "base_url": "https://devapi",
                "access_key": "ak",
                "access_secret": "sk",
                "staff_info_timeout": 2.5,
            }
        },
    )
    assert out.staff_info_timeout == 2.5


def test_test_profile_staff_info_timeout_defaults_when_absent(monkeypatch):
    """test/singlebox 列缺键时回落中性默认 5.0s（不退化生产 provider 的行为）。"""
    out = _test_profile_user_config(
        monkeypatch,
        {
            "dima": {
                "base_url": "https://devapi",
                "access_key": "ak",
                "access_secret": "sk",
            }
        },
    )
    assert out.staff_info_timeout == 5.0


def test_absent_block_uses_neutral_defaults(monkeypatch):
    out = _wh(monkeypatch, {})
    assert out.base_url == ""
    assert out.access_key == ""
    assert out.access_secret == ""
    # Neutral default after OSS-0 #3 (was the corp "alipay" tenant).
    assert out.tenant == "default"


# ── ConfigModule.skill_scan (neutral; corp values via the ``skill_scan`` block) ──


def _skill_scan(monkeypatch, user_config: dict):
    monkeypatch.setattr(config_module, "_user_config", lambda: dict(user_config))
    return ConfigModule().skill_scan()


def test_skill_scan_reads_block(monkeypatch):
    out = _skill_scan(
        monkeypatch,
        {"skill_scan": {"enabled": False, "env": "pre", "max_concurrent_scans": 7}},
    )
    assert out.enabled is False
    assert out.env == "pre"
    assert out.max_concurrent_scans == 7


def test_skill_scan_absent_block_uses_defaults(monkeypatch):
    out = _skill_scan(monkeypatch, {})
    assert out.enabled is True
    assert out.storage_dir == "./data/skills_scan"
