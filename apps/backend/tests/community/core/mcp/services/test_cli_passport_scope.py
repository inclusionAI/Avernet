"""Bootstrap reconciliation of AgentPass CLI scope."""

from __future__ import annotations

from unittest.mock import Mock, patch

import pytest

from agentclaw.community.core.errors import InheritedPassportScopeError
from agentclaw.community.core.mcp.services.cli_passport_scope import (
    CliPassportScopeReconciler,
    build_passport_resource_scope,
    passport_grants_match,
)
from agentclaw.community.core.mcp.services._defaults import (
    clear_registered_default_capabilities,
    get_default_cli_items,
    register_default_cli_items,
)

from agentclaw.community.plugins.community.passport import SelfIssuedPassportPlugin
from agentclaw.community.plugins.local.passport import LocalPassportPlugin
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope


@pytest.fixture
def injected_aicoding_cli_defaults():
    clear_registered_default_capabilities()
    register_default_cli_items(
        "aicoding",
        (
            {
                "cli_code": "injected-legacy-cli",
                "cli_name": "injected-legacy-cli",
                "cli_desc": "Legacy CLI",
            },
        ),
    )
    try:
        yield
    finally:
        clear_registered_default_capabilities()


class _Passport:
    def __init__(self) -> None:
        self.updated: dict | None = None

    def query_agent_passport(self, bot_id: str, owner_id: str) -> dict:
        assert (bot_id, owner_id) == ("bot-1", "owner-1")
        return {
            "clis": self.updated["cli_items"] if self.updated is not None else [{
                "cli_code": "dataphin",
                "cli_name": "historical dataphin",
                "cli_desc": "historical description",
                "identity_mode": "owner",
            }],
            "mcps": [{"mcp_code": "mcp.a", "identity_mode": "caller"}],
        }

    def update_cli_identity_to_agent_principal(self, *, bot_id, user_id, cli_items) -> None:
        self.updated = {"bot_id": bot_id, "user_id": user_id, "cli_items": cli_items}


class _IdentityRepository:
    def list_draft_call_types(self, bot_pk: int, engine_type: str) -> dict[str, str]:
        assert (bot_pk, engine_type) == (7, "openclaw")
        return {}

    def list_draft_cli_call_types(self, bot_pk: int, engine_type: str) -> dict[str, str]:
        assert (bot_pk, engine_type) == (7, "openclaw")
        return {"dataphin": "caller"}


def test_bootstrap_merges_history_default_and_sparse_override_into_one_scope() -> None:
    """Bootstrap merges CLI defaults through the independent scope writer."""
    passport = _Passport()
    reconciler = CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=passport,  # type: ignore[arg-type]
        identity_repository=_IdentityRepository(),  # type: ignore[arg-type]
    )

    result = reconciler.reconcile(
        bot={
            "id": 7,
            "bot_id": "bot-1",
            "owner_id": "owner-1",
            "active_engine": "openclaw",
            "template_type": None,
        }
    )

    assert result.cli_codes == ("dataphin", "deepinsight-cli")
    assert result.updated is True
    assert passport.updated is not None
    assert passport.updated == {
        "bot_id": "bot-1",
        "user_id": "owner-1",
        "cli_items": [
            {
                "cli_code": "dataphin",
                "cli_name": "historical dataphin",
                "cli_desc": "historical description",
                "identity_mode": "caller",
            },
            {
                "cli_code": "deepinsight-cli",
                "cli_name": "deepinsight-cli",
                "cli_desc": "DeepInsight 命令行工具",
                "identity_mode": "owner",
            },
        ],
    }


def test_generalcc_bootstrap_retains_legacy_creation_clis_and_adds_yaml_clis(
    injected_aicoding_cli_defaults,
) -> None:
    """YAML defaults supplement the original generalCC creation scope."""

    class _GeneralCCIdentityRepository:
        def list_draft_call_types(self, bot_pk: int, engine_type: str) -> dict[str, str]:
            assert (bot_pk, engine_type) == (7, "claude_code")
            return {}

        def list_draft_cli_call_types(self, bot_pk: int, engine_type: str) -> dict[str, str]:
            assert (bot_pk, engine_type) == (7, "claude_code")
            return {}

    legacy_items = get_default_cli_items("aicoding")
    passport = _Passport()
    passport.query_agent_passport = lambda _bot_id, _owner_id: {
        "mcps": [],
        "clis": passport.updated["cli_items"] if passport.updated is not None else legacy_items,
    }
    reconciler = CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=passport,  # type: ignore[arg-type]
        identity_repository=_GeneralCCIdentityRepository(),  # type: ignore[arg-type]
    )

    result = reconciler.reconcile(
        bot={
            "id": 7,
            "bot_id": "bot-1",
            "owner_id": "owner-1",
            "active_engine": "claude_code",
            "template_type": "generalCC",
        }
    )

    legacy_codes = [item["cli_code"] for item in legacy_items]
    assert result.cli_codes == (*legacy_codes, "dataphin", "deepinsight-cli", "AntCR")
    assert passport.updated is not None
    assert [
        item["cli_code"] for item in passport.updated["cli_items"]
    ] == [*legacy_codes, "dataphin", "deepinsight-cli", "AntCR"]


def test_bootstrap_leaves_mcp_identity_to_the_mcp_writer() -> None:
    """An MCP override does not trigger an independent CLI scope write."""

    class _McpOverrideRepository(_IdentityRepository):
        def list_draft_call_types(self, bot_pk: int, engine_type: str) -> dict[str, str]:
            assert (bot_pk, engine_type) == (7, "claude_code")
            return {"mcp.a": "caller"}

        def list_draft_cli_call_types(self, bot_pk: int, engine_type: str) -> dict[str, str]:
            assert (bot_pk, engine_type) == (7, "claude_code")
            return {}

    passport = _Passport()
    passport.query_agent_passport = lambda _bot_id, _owner_id: {
        "clis": [],
        "mcps": [{"mcp_code": "mcp.a", "identity_mode": "owner"}],
    }
    reconciler = CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=passport,  # type: ignore[arg-type]
        identity_repository=_McpOverrideRepository(),  # type: ignore[arg-type]
    )

    result = reconciler.reconcile(
        bot={
            "id": 7,
            "bot_id": "bot-1",
            "owner_id": "owner-1",
            "active_engine": "claude_code",
            "template_type": "normalCC",
        }
    )

    assert result.cli_codes == ()
    assert result.updated is False
    assert passport.updated is None


def test_reconcile_query_failure_logs_error_type_without_passport_details() -> None:
    class _FailingPassport(_Passport):
        def query_agent_passport(self, bot_id: str, owner_id: str) -> dict:
            raise RuntimeError("passport-token-secret")

    reconciler = CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=_FailingPassport(),  # type: ignore[arg-type]
        identity_repository=_IdentityRepository(),  # type: ignore[arg-type]
    )
    with patch(
        "agentclaw.community.core.mcp.services.cli_passport_scope.logger"
    ) as logger:
        with pytest.raises(RuntimeError):
            reconciler.reconcile(
                bot={
                    "id": 7,
                    "bot_id": "bot-1",
                    "owner_id": "owner-1",
                    "active_engine": "openclaw",
                }
            )

    logged = " ".join(str(call) for call in logger.method_calls)
    assert "cli_passport_reconcile_failed" in logged
    assert "RuntimeError" in logged
    assert "passport-token-secret" not in logged


def test_reconcile_update_failure_logs_scope_event_without_passport_details() -> None:
    """The overwrite failure is visible without leaking the external response."""

    class _UpdateFailingPassport(_Passport):
        def update_cli_identity_to_agent_principal(self, **kwargs: object) -> None:
            raise RuntimeError("passport-token-secret")

    reconciler = CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=_UpdateFailingPassport(),  # type: ignore[arg-type]
        identity_repository=_IdentityRepository(),  # type: ignore[arg-type]
    )
    with patch(
        "agentclaw.community.core.mcp.services.cli_passport_scope.logger"
    ) as logger:
        with pytest.raises(RuntimeError):
            reconciler.reconcile(
                bot={
                    "id": 7,
                    "bot_id": "bot-1",
                    "owner_id": "owner-1",
                    "active_engine": "openclaw",
                }
            )

    logged = " ".join(str(call) for call in logger.method_calls)
    assert "agentpass_cli_scope_update_requested" in logged
    assert "agentpass_cli_scope_update_failed" in logged
    assert "status=failed" in logged
    assert "cli_passport_reconcile_failed" in logged
    assert "duration_ms" in logged
    assert "passport-token-secret" not in logged


def test_reconcile_update_success_logs_status_and_duration_without_scope_contents() -> None:
    """The external AgentPass success event remains low-sensitive and auditable."""
    reconciler = CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=_Passport(),  # type: ignore[arg-type]
        identity_repository=_IdentityRepository(),  # type: ignore[arg-type]
    )

    with patch(
        "agentclaw.community.core.mcp.services.cli_passport_scope.logger"
    ) as logger:
        reconciler.reconcile(
            bot={
                "id": 7,
                "bot_id": "bot-1",
                "owner_id": "owner-1",
                "active_engine": "openclaw",
            }
        )

    logged = " ".join(str(call) for call in logger.method_calls)
    assert "agentpass_cli_scope_update_succeeded" in logged
    assert "status=succeeded" in logged
    assert "duration_ms" in logged
    assert "passport-token-secret" not in logged


@pytest.mark.parametrize(
    "passport",
    [
        None,
        {"mcps": [None], "clis": []},
        {"mcps": [{"mcp_code": "mcp.a"}, {"mcp_code": "mcp.a"}], "clis": []},
        {"mcps": [{"mcp_code": "mcp.a", "identity_mode": "invalid"}], "clis": []},
    ],
)
def test_shared_scope_builder_rejects_malformed_agentpass_mcp_snapshot(passport: object) -> None:
    """Malformed history never reaches an overwrite writer as guessed owner scope."""
    with pytest.raises(ValueError):
        build_passport_resource_scope(
            passport,  # type: ignore[arg-type]
            desired_mcp_items=[],
            mcp_identity_modes={},
        )


@pytest.mark.parametrize(
    "desired_items",
    [
        [
            {"mcp_code": "mcp.a", "identity_mode": "owner"},
            {"mcp_code": "mcp.a", "identity_mode": "owner"},
        ],
        [{"mcp_code": "mcp.a", "identity_mode": "invalid"}],
    ],
)
def test_shared_scope_builder_rejects_invalid_desired_identity(
    desired_items: list[dict[str, str]],
) -> None:
    """A writer cannot submit duplicated membership or an invalid identity mode."""
    with pytest.raises(ValueError):
        build_passport_resource_scope(
            {"mcps": [], "clis": []},
            desired_mcp_items=desired_items,  # type: ignore[arg-type]
            mcp_identity_modes={},
        )


def test_current_scope_read_validates_template_and_bot_fields() -> None:
    """Read-only Bootstrap scope access uses the same fail-closed inputs."""
    reconciler = CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=_Passport(),  # type: ignore[arg-type]
        identity_repository=_IdentityRepository(),  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="template_type"):
        reconciler.current_passport_cli_items(
            bot={
                "id": 7,
                "bot_id": "bot-1",
                "owner_id": "owner-1",
                "active_engine": "openclaw",
                "template_type": 1,
            }
        )
    with pytest.raises(ValueError, match="bot_id"):
        reconciler.reconcile(
            bot={"id": 7, "owner_id": "owner-1", "active_engine": "openclaw"}
        )


@pytest.mark.parametrize(
    ("engine_type", "template_type", "expected"),
    [
        ("openclaw", None, True),
        ("claude_code", "generalCC", True),
        ("claude_code", "mcptestpq", True),
        ("claude_code", "normalCC", False),
        ("claude_code", None, False),
        ("aicoding", None, False),
    ],
)
def test_reconciler_exposes_phase_one_cli_profile_gate(
    engine_type: str, template_type: str | None, expected: bool
) -> None:
    reconciler = CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=_Passport(),  # type: ignore[arg-type]
        identity_repository=_IdentityRepository(),  # type: ignore[arg-type]
    )

    assert reconciler.supports_profile(
        bot={"active_engine": engine_type, "template_type": template_type}
    ) is expected


_BOT = {
    "id": 7,
    "bot_id": "bot-1",
    "owner_id": "owner-1",
    "active_engine": "openclaw",
    "template_type": None,
}


def _reconciler(passport: _Passport) -> CliPassportScopeReconciler:
    return CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=passport,  # type: ignore[arg-type]
        identity_repository=_IdentityRepository(),  # type: ignore[arg-type]
    )


def test_ensure_grants_merges_batch_and_preserves_existing_identities() -> None:
    passport = _Passport()
    reconciler = _reconciler(passport)

    reconciler.ensure_cli_grants(bot=_BOT, items=[
        {"cli_code": "dataphin", "identity_mode": "caller"},
        {"cli_code": "yuque-cli", "cli_name": "yuque-cli", "identity_mode": "caller"},
        {"cli_code": "deepinsight-cli"},
    ])

    assert passport.updated is not None
    assert set(passport.updated) == {"bot_id", "user_id", "cli_items"}
    assert [(item["cli_code"], item["identity_mode"]) for item in passport.updated["cli_items"]] == [
        ("dataphin", "owner"), ("yuque-cli", "caller"), ("deepinsight-cli", "owner"),
    ]
    assert passport.query_agent_passport("bot-1", "owner-1")["mcps"] == [
        {"mcp_code": "mcp.a", "identity_mode": "caller"},
    ]


def test_ensure_grants_rejects_an_acknowledged_write_that_does_not_persist() -> None:
    class _DroppingPassport(_Passport):
        def update_cli_identity_to_agent_principal(self, **kwargs: object) -> None:
            pass

    with pytest.raises(ValueError, match="missing from Passport"):
        _reconciler(_DroppingPassport()).ensure_cli_grants(
            bot=_BOT, items=[{"cli_code": "yuque-cli"}],
        )


@pytest.mark.parametrize("plugin", [SelfIssuedPassportPlugin, LocalPassportPlugin])
def test_public_passport_implementations_round_trip_cli_scope_in_one_tenant(plugin):
    passport = plugin()
    cli_items = [{"cli_code": "example-cli", "identity_mode": "caller", "cli_name": None, "cli_desc": None}]
    passport.update_cli_identity_to_agent_principal(bot_id="bot", user_id="owner", cli_items=cli_items)

    assert passport.query_passport_clis("bot", "owner") == cli_items
    assert passport.query_agent_passport("bot", "owner")["mcps"] == []
    assert passport.query_passport_clis("bot", "other-owner") == []
    with avernet_tenant_scope("other-tenant"):
        assert passport.query_passport_clis("bot", "owner") == []
    assert passport.query_passport_clis("bot", "owner") == cli_items


def test_caller_grant_waits_for_an_in_progress_grant_write() -> None:
    passport = _Passport()
    cache = Mock()
    cache.acquire_lock_strict.side_effect = [None, "lock-token"]
    reconciler = CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=passport, identity_repository=_IdentityRepository(), grant_cache=cache,
    )

    reconciler.ensure_cli_grants(
        bot=_BOT, items=[{"cli_code": "dataphin", "identity_mode": "caller"}],
        require_draft_identity=True,
    )

    assert passport.query_agent_passport("bot-1", "owner-1")["clis"][0]["identity_mode"] == "caller"
    cache.release_lock.assert_called_once()


def test_reconcile_waits_for_an_in_progress_grant_write() -> None:
    passport = _Passport()
    cache = Mock()
    cache.acquire_lock_strict.side_effect = [None, "lock-token"]
    reconciler = CliPassportScopeReconciler(
        bot_repository=Mock(),
        passport_plugin=passport,  # type: ignore[arg-type]
        identity_repository=_IdentityRepository(),  # type: ignore[arg-type]
        grant_cache=cache,
    )

    result = reconciler.reconcile(bot=_BOT)

    assert result.updated
    assert passport.query_agent_passport("bot-1", "owner-1")["clis"][0]["identity_mode"] == "caller"
    assert cache.acquire_lock_strict.call_count == 2
    cache.release_lock.assert_called_once()


def test_ensure_grants_requires_a_snapshot_before_replacing_scope() -> None:
    passport = _Passport()
    passport.query_agent_passport = Mock(return_value=None)

    with pytest.raises(ValueError, match="Passport scope is unavailable"):
        _reconciler(passport).ensure_cli_grants(bot=_BOT, items=[{"cli_code": "example-cli"}])

    assert passport.updated is None


@pytest.mark.parametrize("target_identity", ["caller", "owner"])
def test_grant_comparison_checks_execution_identity_and_ignores_order(target_identity):
    current = {
        "mcps": [
            {"mcp_code": "mcp.a", "mcp_name": "Display name", "identity_mode": "caller"},
            {"mcp_code": "mcp.b"},
        ],
        "clis": [],
    }
    scope = build_passport_resource_scope(
        current,
        desired_mcp_items=[
            {"mcp_code": "mcp.b", "identity_mode": "owner"},
            {"mcp_code": "mcp.a", "identity_mode": "caller"},
        ],
        mcp_identity_modes={"mcp.a": target_identity},
    )

    assert passport_grants_match(current, scope) is (target_identity == "caller")


@pytest.fixture
def inherited_cli_scope():
    passport = Mock()
    passport.query_agent_passport.return_value = {
        "clis": [
            {"cli_code": "dataphin", "identity_mode": "owner"},
            {"cli_code": "other-cli", "identity_mode": "caller"},
        ],
    }
    identities = Mock()
    identities.list_draft_cli_call_types.return_value = {"dataphin": "caller"}
    identities.list_default_cli_exclusions.return_value = []
    bots = Mock()
    bots.get_by_id_and_entity.return_value = {"owner_id": "source-owner"}
    reconciler = CliPassportScopeReconciler(
        passport_plugin=passport, bot_repository=bots, identity_repository=identities,
    )
    bot = {
        "id": 7, "bot_id": "child", "owner_id": "owner-1", "entity_id": "entity-1",
        "active_engine": "openclaw", "identity_bot_id": "source",
    }
    return reconciler, bot, passport, identities


@pytest.mark.parametrize(
    ("code", "mode", "require_draft_identity", "error"),
    [
        ("other-cli", "owner", False, None),
        ("other-cli", "caller", True, None),
        ("other-cli", "owner", True, "CLI identity mode differs for: other-cli"),
        ("missing-cli", "owner", False, "Missing CLI grants: missing-cli"),
    ],
)
def test_inherited_cli_grants_are_read_only(inherited_cli_scope, code, mode, require_draft_identity, error):
    reconciler, bot, passport, identities = inherited_cli_scope
    kwargs = {
        "bot": bot, "items": [{"cli_code": code, "identity_mode": mode}],
        "require_draft_identity": require_draft_identity,
    }
    if error is None:
        reconciler.ensure_cli_grants(**kwargs)
    else:
        with pytest.raises(InheritedPassportScopeError, match=rf"{error}.*Bot 'source'"):
            reconciler.ensure_cli_grants(**kwargs)

    passport.query_agent_passport.assert_called_once_with("source", "source-owner", entity_id="entity-1")
    passport.update_cli_identity_to_agent_principal.assert_not_called()
    identities.list_draft_cli_call_types.assert_not_called()


def test_inherited_bootstrap_projects_only_granted_defaults(inherited_cli_scope):
    reconciler, bot, passport, identities = inherited_cli_scope

    result = reconciler.reconcile(bot=bot)

    assert result.cli_codes == ("dataphin", "other-cli")
    assert result.default_cli_codes == ("dataphin",)
    assert result.updated is False
    passport.query_agent_passport.assert_called_once_with("source", "source-owner", entity_id="entity-1")
    passport.update_cli_identity_to_agent_principal.assert_not_called()
    identities.list_draft_cli_call_types.assert_not_called()


def test_inherited_cli_scope_uses_source_passport_owner():
    passport = SelfIssuedPassportPlugin()
    passport.update_cli_identity_to_agent_principal(
        bot_id="source",
        user_id="source-owner",
        cli_items=[{"cli_code": "dataphin", "identity_mode": "owner"}],
    )
    child = {
        **_BOT, "bot_id": "child", "owner_id": "child-owner",
        "entity_id": "team-entity", "identity_bot_id": "source",
    }

    bots = Mock()
    bots.get_by_id_and_entity.return_value = {"owner_id": "source-owner"}
    reconciler = CliPassportScopeReconciler(
        passport_plugin=passport, bot_repository=bots, identity_repository=_IdentityRepository(),
    )

    reconciler.ensure_cli_grants(bot=child, items=[{"cli_code": "dataphin"}])
    assert reconciler.reconcile(bot=child).default_cli_codes == ("dataphin",)

    assert bots.get_by_id_and_entity.call_count == 2
    bots.get_by_id_and_entity.assert_called_with("source", "team-entity")
