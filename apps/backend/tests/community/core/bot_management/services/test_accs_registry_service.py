"""AccsBotRegistryService（v2）单测 + BotService 挂载点行为测试。

规格：agentcoding docs/specs/2026-12-01-ocb-accs-lifecycle-sync.md §14.1/§14.4
- 未配置（空 base_url）⇒ 整层跳过，不发请求、不打错误。
- 写操作必带 Idempotency-Key + Source-Revision；GET 不带。
- 双凭证：POST/GET 用 token；DELETE（cleanup）用 cleanup_token。
- 禁发字段：schemaVersion/tenantId/environment/source/name/ownerRef 不出网。
- principalRef 单段单次编码：agent:B → agent%3AB（禁止双重编码）。
- 非 2xx / 网络异常 ⇒ AccsRegistryError，由挂载点 best-effort 捕获。
"""
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.bot_management.services.accs_registry_service import (
    RETRY_AFTER_ENSURE,
    RETRY_TRANSIENT,
    STOP_FOR_HUMANS,
    RECONCILE_LATER,
    AccsBotRegistryService,
    AccsRegistryError,
)
from agentclaw.community.core.bot_management.services.bot_service import BotService
from agentclaw.community.di.accs_registry_config import AccsRegistryConfig

CONFIGURED = AccsRegistryConfig(
    base_url="https://accs.example", token="s2s-token", cleanup_token="cleanup-token"
)
PATH_ENSURE = "/internal/v1/teams:ensure"
PATH_CHANGE = "/internal/v1/memberships:change"


def _response(status: int = 200, text: str = "") -> MagicMock:
    response = MagicMock()
    response.status_code = status
    response.text = text
    response.raise_for_status.return_value = None
    if text.startswith("{"):
        import json as _json

        response.json.return_value = _json.loads(text)
    if status >= 300:
        import httpx

        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "err", request=MagicMock(), response=response
        )
    return response


def _service(config: AccsRegistryConfig = CONFIGURED, http: MagicMock | None = None):
    client = http or MagicMock()
    client.post.return_value = _response()
    client.get.return_value = _response(text='{"items": [], "nextCursor": null}')
    return AccsBotRegistryService(http_client=client, config=config), client


# ── 未配置：合法形态，整层跳过 ────────────────────────────────────────────
@pytest.mark.parametrize(
    "call",
    [
        lambda svc: svc.ensure_team(coordinator_ref="agent:a", idempotency_key="k", revision=1),
        lambda svc: svc.join(to_ref="agent:a", members=[{"principalRef": "agent:b"}],
                             idempotency_key="k", revision=1),
        lambda svc: svc.leave(from_ref="agent:a", members=[{"principalRef": "agent:b"}],
                               idempotency_key="k", revision=1),
        lambda svc: svc.move(from_ref="agent:a", to_ref="agent:c",
                             members=[{"principalRef": "agent:b"}],
                             idempotency_key="k", revision=1),
        lambda svc: svc.retire_principal(principal_ref="agent:b",
                                         idempotency_key="k", revision=1),
    ],
)
def test_unconfigured_skips_every_write_method_without_request(call):
    svc, client = _service(config=AccsRegistryConfig())
    assert call(svc) is False
    client.post.assert_not_called()
    client.delete.assert_not_called()


def test_unconfigured_list_team_bindings_returns_none():
    svc, client = _service(config=AccsRegistryConfig())
    assert svc.list_team_bindings() is None
    client.get.assert_not_called()


# ── ensure_team / join / move：路由、载荷、幂等头 ─────────────────────────
def test_ensure_team_posts_coordinator_only_with_write_headers():
    svc, client = _service()
    assert svc.ensure_team(
        coordinator_ref="agent:arch-1", idempotency_key="ocb-ensure-arch-1-1999", revision=1999
    ) is True
    path, kwargs = client.post.call_args.args, client.post.call_args.kwargs
    assert path[0] == PATH_ENSURE
    # team 的 human 成员是 accs 侧独立概念——OCB 不发 memberRefs
    assert kwargs["json"] == {"coordinatorRef": "agent:arch-1"}
    assert kwargs["headers"]["Authorization"] == "Bearer s2s-token"
    assert kwargs["headers"]["Idempotency-Key"] == "ocb-ensure-arch-1-1999"
    assert kwargs["headers"]["Source-Revision"] == "1999"
    # 禁发字段
    for banned in ("schemaVersion", "tenantId", "environment", "source", "name", "ownerRef"):
        assert banned not in kwargs["json"]


def test_join_posts_to_team_with_members_and_no_role():
    svc, client = _service()
    assert svc.join(
        to_ref="agent:arch-1",
        members=[{"principalRef": "agent:app-1"}],
        idempotency_key="ocb-join-app-1-1999", revision=1999,
    ) is True
    path, kwargs = client.post.call_args.args, client.post.call_args.kwargs
    assert path[0] == PATH_CHANGE
    assert kwargs["json"] == {
        "to": "agent:arch-1",
        "members": [{"principalRef": "agent:app-1"}],
    }


def test_move_posts_from_to_and_members_atomically():
    svc, client = _service()
    assert svc.move(
        from_ref="agent:arch-old", to_ref="agent:arch-new",
        members=[{"principalRef": "agent:app-1"},
                 {"principalRef": "agent:qc-1", "role": "quality"}],
        idempotency_key="k", revision=2,
    ) is True
    kwargs = client.post.call_args.kwargs
    assert kwargs["json"] == {
        "from": "agent:arch-old",
        "to": "agent:arch-new",
        "members": [
            {"principalRef": "agent:app-1"},
            {"principalRef": "agent:qc-1", "role": "quality"},
        ],
    }


def test_leave_posts_from_only():
    svc, client = _service()
    assert svc.leave(
        from_ref="agent:arch-1", members=[{"principalRef": "agent:app-1"}],
        idempotency_key="k", revision=3,
    ) is True
    assert client.post.call_args.kwargs["json"] == {
        "from": "agent:arch-1",
        "members": [{"principalRef": "agent:app-1"}],
    }


def test_change_memberships_rejects_empty_or_overlarge_batches():
    svc, client = _service()
    for members in ([], [{"principalRef": f"agent:b{i}"} for i in range(501)]):
        with pytest.raises(AccsRegistryError) as exc:
            svc.change_memberships(from_ref=None, to_ref="agent:a",
                                   members=members, idempotency_key="k", revision=1)
        # 出网前的客户端预检：无 HTTP 请求产生
        assert exc.value.status is None
    client.post.assert_not_called()


# ── retire_principal：双凭证 + 单段单次编码 ───────────────────────────────
def test_retire_principal_uses_cleanup_token_and_single_segment_encoding():
    svc, client = _service()
    client.delete.return_value = _response(status=204)
    assert svc.retire_principal(
        principal_ref="agent:B", idempotency_key="ocb-retire-B-1", revision=1
    ) is True
    path, kwargs = client.delete.call_args.args, client.delete.call_args.kwargs
    # 单段单次编码：agent:B → agent%3AB，绝不双重编码
    assert path[0] == "/internal/v1/principals/agent%3AB/memberships"
    assert kwargs["headers"]["Authorization"] == "Bearer cleanup-token"
    assert kwargs["headers"]["Idempotency-Key"] == "ocb-retire-B-1"
    assert kwargs["headers"]["Source-Revision"] == "1"


def test_retire_principal_rejects_human_principals():
    svc, client = _service()
    with pytest.raises(AccsRegistryError):
        svc.retire_principal(
            principal_ref="human:u1", idempotency_key="k", revision=1
        )
    client.delete.assert_not_called()


# ── 对账读面 ──────────────────────────────────────────────────────────────
def test_list_team_bindings_is_read_only_with_pagination_params():
    svc, client = _service()
    client.get.return_value = _response(
        text='{"items": [{"teamId": "t1"}], "nextCursor": "t1"}'
    )
    items = svc.list_team_bindings(coordinator_ref="agent:arch-1", cursor="t0")
    path, kwargs = client.get.call_args.args, client.get.call_args.kwargs
    assert path[0].startswith("/internal/v1/team-bindings?")
    assert "coordinatorRef=agent%3Aarch-1" in path[0]
    assert "cursor=t0" in path[0]
    assert "Idempotency-Key" not in kwargs["headers"]
    assert kwargs["headers"]["Authorization"] == "Bearer s2s-token"
    assert items == [{"teamId": "t1"}]


def test_list_team_bindings_clamps_limit_into_contract_range():
    svc, client = _service()
    svc.list_team_bindings(limit=9999)
    assert "limit=100" in client.get.call_args.args[0]


# ── 错误分类（动作表）──────────────────────────────────────────────────────
def test_non_2xx_raises_registry_error_with_parsed_code_and_action():
    svc, client = _service()
    client.post.return_value = _response(
        status=409, text='{"code":"TARGET_TEAM_MISSING","message":"team gone"}'
    )
    with pytest.raises(AccsRegistryError) as exc:
        svc.join(to_ref="agent:a", members=[{"principalRef": "agent:b"}],
                 idempotency_key="k", revision=1)
    assert exc.value.status == 409
    assert exc.value.code == "TARGET_TEAM_MISSING"
    assert exc.value.action == RETRY_AFTER_ENSURE
    assert "team gone" in exc.value.detail


def test_idempotency_conflict_maps_to_stop_for_humans():
    svc, client = _service()
    client.post.return_value = _response(
        status=409, text='{"code":"IDEMPOTENCY_CONFLICT"}'
    )
    with pytest.raises(AccsRegistryError) as exc:
        svc.move(from_ref="agent:a", to_ref="agent:b",
                 members=[{"principalRef": "agent:c"}], idempotency_key="k", revision=1)
    assert exc.value.action == STOP_FOR_HUMANS


def test_stale_change_maps_to_reconcile_later():
    svc, client = _service()
    client.post.return_value = _response(status=409, text='{"code":"STALE_CHANGE"}')
    with pytest.raises(AccsRegistryError) as exc:
        svc.join(to_ref="agent:a", members=[{"principalRef": "agent:b"}],
                 idempotency_key="k", revision=1)
    assert exc.value.action == RECONCILE_LATER


def test_transient_5xx_maps_to_retry_transient():
    svc, client = _service()
    client.post.return_value = _response(status=503, text="unavailable")
    with pytest.raises(AccsRegistryError) as exc:
        svc.join(to_ref="agent:a", members=[{"principalRef": "agent:b"}],
                 idempotency_key="k", revision=1)
    assert exc.value.code is None
    assert exc.value.action == RETRY_TRANSIENT


# ── 幂等键 / revision 派生 ────────────────────────────────────────────────
def test_build_idempotency_key_is_stable_and_contract_shaped():
    key = AccsBotRegistryService.build_idempotency_key("join", "bot-1", 1234)
    assert key == "ocb-join-bot-1-1234"
    assert AccsBotRegistryService.build_idempotency_key("join", "bot-1", 1234) == key
    assert len(key.encode()) <= 128
    assert " " not in key
    long_key = AccsBotRegistryService.build_idempotency_key("j", "x" * 200, 1)
    assert len(long_key.encode()) <= 128


def test_build_group_fact_key_is_order_insensitive():
    assert (
        AccsBotRegistryService.build_group_fact_key(["a", "b"])
        == AccsBotRegistryService.build_group_fact_key(["b", "a"])
        != AccsBotRegistryService.build_group_fact_key(["a", "c"])
    )


def test_revision_from_timestamp_parses_rows_and_falls_back():
    rev_dt = AccsBotRegistryService.revision_from_timestamp(
        datetime(2026, 12, 1, tzinfo=timezone.utc)
    )
    assert rev_dt == int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
    rev_iso = AccsBotRegistryService.revision_from_timestamp("2026-12-01T08:30:00Z")
    assert rev_iso > 1764000000000
    rev_fallback = AccsBotRegistryService.revision_from_timestamp(None)
    assert rev_fallback > rev_iso


# ── BotService 挂载点行为 ────────────────────────────────────────────────
def _bot_service(accs: MagicMock | None = None) -> BotService:
    svc = BotService.__new__(BotService)
    svc._accs_registry = accs
    svc._template_service = MagicMock()
    return svc


def test_create_mount_ensures_architect_team_coordinator_only():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_to_accs_registry(
        bot_id="arch-1",
        owner_id="u1",
        ext={"is_domain_bot": True},
        template_config=None,
        log_context="create_bot",
        fact_modified="2026-12-01T00:00:00Z",
    )
    accs.ensure_team.assert_called_once_with(
        coordinator_ref="agent:arch-1",
        idempotency_key=AccsBotRegistryService.build_idempotency_key(
            "ensure", "arch-1",
            AccsBotRegistryService.revision_from_timestamp("2026-12-01T00:00:00Z"),
        ),
        revision=AccsBotRegistryService.revision_from_timestamp("2026-12-01T00:00:00Z"),
    )
    # 不发任何 human 成员（team human 成员 = accs 侧概念，≠ 协作者/owner）
    assert "member_refs" not in accs.ensure_team.call_args.kwargs


def test_create_mount_joins_application_bot_without_role():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_to_accs_registry(
        bot_id="app-1",
        owner_id="u1",
        ext={},
        template_config={"architect_bot_id": "arch-1"},
        log_context="create_bot",
        fact_modified="2026-12-01T00:00:00Z",
    )
    accs.join.assert_called_once_with(
        to_ref="agent:arch-1",
        members=[{"principalRef": "agent:app-1"}],
        idempotency_key=AccsBotRegistryService.build_idempotency_key(
            "join", "app-1",
            AccsBotRegistryService.revision_from_timestamp("2026-12-01T00:00:00Z"),
        ),
        revision=AccsBotRegistryService.revision_from_timestamp("2026-12-01T00:00:00Z"),
    )


def test_create_mount_skips_bots_outside_the_accs_directory():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_to_accs_registry(
        bot_id="p-1", owner_id="u1", ext={}, template_config={"x": 1},
        log_context="create_bot",
    )
    accs.ensure_team.assert_not_called()
    accs.join.assert_not_called()


def test_delete_mount_retires_agent_principal_including_architect():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_delete_to_accs(
        "arch-1", "u1", fact_modified="2026-12-01T00:00:00Z"
    )
    _bot_service(accs)._sync_bot_delete_to_accs(
        "app-1", "u1", fact_modified="2026-12-01T00:00:00Z"
    )
    assert [
        c.kwargs["principal_ref"] for c in accs.retire_principal.call_args_list
    ] == ["agent:arch-1", "agent:app-1"]


def test_delete_mount_skips_default_bot_restart_semantics():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_delete_to_accs("default", "u1")
    accs.retire_principal.assert_not_called()


def test_mount_swallows_accs_failures_and_missing_client():
    accs = MagicMock()
    accs.join.side_effect = AccsRegistryError("join", 503, "down")
    # accs 故障绝不阻断主流程
    _bot_service(accs)._sync_bot_to_accs_registry(
        bot_id="app-1", owner_id="u1", ext={},
        template_config={"architect_bot_id": "arch-1"}, log_context="create_bot",
    )
    accs.retire_principal.side_effect = AccsRegistryError("retire_principal", 503, "down")
    _bot_service(accs)._sync_bot_delete_to_accs("app-1", "u1")
    # 无客户端（未注入）＝ no-op
    _bot_service()._sync_bot_to_accs_registry(
        bot_id="app-1", owner_id="u1", ext={}, template_config=None, log_context="c",
    )
    _bot_service()._sync_bot_delete_to_accs("app-1", "u1")


def test_reentry_mount_resolves_architect_from_persisted_template():
    accs = MagicMock()
    svc = _bot_service(accs)
    svc._template_service.get_template.return_value = {
        "ext": {"architect_bot_id": "arch-1"}
    }
    svc._sync_bot_to_accs_registry(
        bot_id="app-1", owner_id="u1", ext={}, template_config=None,
        log_context="create_bot.reentry",
    )
    accs.join.assert_called_once()
    assert accs.join.call_args.kwargs["to_ref"] == "agent:arch-1"
