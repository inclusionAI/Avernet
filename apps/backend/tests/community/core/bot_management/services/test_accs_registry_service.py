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
    INVALID_REQUEST,
    AccsBotRegistryService,
    AccsRegistryError,
)
from agentclaw.community.core.bot_management.services.bot_service import BotService
from agentclaw.community.di.accs_registry_config import AccsRegistryConfig

CONFIGURED = AccsRegistryConfig(
    base_url="https://accs.example", token="test-token", cleanup_token="sample"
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
        lambda svc: svc.move(from_ref="agent:a", to_ref="agent:c",
                             members=[{"principalRef": "agent:b"}],
                             idempotency_key="k", revision=1),
        lambda svc: svc.retire_principal(principal_ref="agent:b",
                                         idempotency_key="k", revision=1),
        lambda svc: svc.retire_principal(principal_ref="agent:b",
                                         idempotency_key="k", revision=1),
        lambda svc: svc.ensure_team_for_architect(
            {"bot_id": "a", "owner_id": "u1", "gmt_modified": "2026-12-01T00:00:00Z"}
        ),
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
def test_ensure_team_posts_coordinator_with_owner_member_and_write_headers():
    svc, client = _service()
    assert svc.ensure_team(
        coordinator_ref="agent:arch-1",
        member_refs=["human:u001"],
        idempotency_key="ocb-ensure-arch-1-1999", revision=1999,
    ) is True
    path, kwargs = client.post.call_args.args, client.post.call_args.kwargs
    assert path[0] == PATH_ENSURE
    # 初始成员携带架构 Bot 的真实 owner 引用（仅 owner，非协作者集合）；
    # accs 对已存在的队不补装初始成员，必须首次建队时就位
    assert kwargs["json"] == {
        "coordinatorRef": "agent:arch-1",
        "memberRefs": ["human:u001"],
    }
    assert kwargs["headers"]["Authorization"] == "Bearer test-token"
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


def test_ensure_team_for_architect_assembles_owner_member_and_derived_headers():
    # 全部建队路径（create 主路径 / join/move 的 TARGET_TEAM_MISSING 兜底）
    # 的共享装配口：载荷由架构师行派生，幂等头由行时间派生。
    svc, client = _service()
    assert svc.ensure_team_for_architect({
        "bot_id": "arch-9", "owner_id": "u1", "gmt_modified": "2026-12-01T00:00:00Z",
    }) is True
    path, kwargs = client.post.call_args.args, client.post.call_args.kwargs
    revision = AccsBotRegistryService.revision_from_timestamp("2026-12-01T00:00:00Z")
    assert path[0] == PATH_ENSURE
    assert kwargs["json"] == {
        "coordinatorRef": "agent:arch-9",
        "memberRefs": ["human:u1"],
    }
    assert kwargs["headers"]["Idempotency-Key"] == (
        AccsBotRegistryService.build_idempotency_key("ensure", "arch-9", revision)
    )
    assert kwargs["headers"]["Source-Revision"] == str(revision)


def test_ensure_team_for_architect_omits_member_refs_when_owner_unresolvable():
    # owner_id 与 modifier_id 均缺：省略 memberRefs，绝不发 "human:" 空引用
    svc, client = _service()
    assert svc.ensure_team_for_architect({
        "bot_id": "arch-9", "gmt_modified": "2026-12-01T00:00:00Z",
    }) is True
    assert client.post.call_args.kwargs["json"] == {"coordinatorRef": "agent:arch-9"}
    # owner_id 缺失时回退 modifier_id，口径与 rebind 兜底一致
    assert svc.ensure_team_for_architect({
        "bot_id": "arch-9", "modifier_id": "m1",
        "gmt_modified": "2026-12-01T00:00:00Z",
    }) is True
    assert client.post.call_args.kwargs["json"] == {
        "coordinatorRef": "agent:arch-9",
        "memberRefs": ["human:m1"],
    }


def test_ensure_team_for_architect_requires_row_identity():
    svc, _ = _service()
    with pytest.raises(AccsRegistryError) as exc:
        svc.ensure_team_for_architect({"owner_id": "u1"})
    assert exc.value.action == INVALID_REQUEST


def test_change_memberships_rejects_empty_or_overlarge_batches():
    svc, client = _service()
    for members in ([], [{"principalRef": f"agent:b{i}"} for i in range(501)]):
        with pytest.raises(AccsRegistryError) as exc:
            svc.change_memberships(from_ref=None, to_ref="agent:a",
                                   members=members, idempotency_key="k", revision=1)
        # 出网前的客户端预检：无 HTTP 请求产生；不是暂态——重试永远不会
        # 成功，独立 action 便于告警按「修输入」而非「等一会」处置
        assert exc.value.status is None
        assert exc.value.action == INVALID_REQUEST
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
    assert kwargs["headers"]["Authorization"] == "Bearer sample"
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
def test_list_team_bindings_returns_full_page_with_cursor():
    svc, client = _service()
    client.get.return_value = _response(
        text='{"items": [{"teamId": "t1"}], "nextCursor": "t1"}'
    )
    page = svc.list_team_bindings(coordinator_ref="agent:arch-1", cursor="t0")
    path, kwargs = client.get.call_args.args, client.get.call_args.kwargs
    assert path[0].startswith("/internal/v1/team-bindings?")
    assert "coordinatorRef=agent%3Aarch-1" in path[0]
    assert "cursor=t0" in path[0]
    assert "Idempotency-Key" not in kwargs["headers"]
    assert kwargs["headers"]["Authorization"] == "Bearer test-token"
    # 整页返回：丢 nextCursor 对账就翻不了页
    assert page == {"items": [{"teamId": "t1"}], "nextCursor": "t1"}


def test_list_team_bindings_normalizes_missing_fields_on_last_page():
    svc, client = _service()
    client.get.return_value = _response(text='{"items": []}')
    page = svc.list_team_bindings()
    assert page == {"items": [], "nextCursor": None}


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


def test_source_team_missing_maps_to_reconcile_never_ensure_rebuild():
    svc, client = _service()
    client.post.return_value = _response(status=409, text='{"code":"SOURCE_TEAM_MISSING"}')
    with pytest.raises(AccsRegistryError) as exc:
        svc.move(from_ref="agent:a", to_ref="agent:b",
                 members=[{"principalRef": "agent:c"}], idempotency_key="k", revision=1)
    # 源队缺失是事实侧异常（未注册/已注销）：转对账核实，不补建也不原样重试
    assert exc.value.action == RECONCILE_LATER
    assert exc.value.action != RETRY_AFTER_ENSURE


def test_transient_5xx_maps_to_retry_transient():
    svc, client = _service()
    client.post.return_value = _response(status=503, text="unavailable")
    with pytest.raises(AccsRegistryError) as exc:
        svc.join(to_ref="agent:a", members=[{"principalRef": "agent:b"}],
                 idempotency_key="k", revision=1)
    assert exc.value.code is None
    assert exc.value.action == RETRY_TRANSIENT


def test_error_code_parses_from_json_field_even_deep_in_a_long_body():
    # 错误体不截断后再解析：code 字段出现在长 detail 之后的任意位置都必须
    # 解析得到——截断会静默落成 RETRY_TRANSIENT，把可兜底的 TARGET_TEAM_MISSING
    # 误导给暂态重试。
    svc, client = _service()
    long_detail = '{"message":"' + "x" * 2000 + '","code":"TARGET_TEAM_MISSING"}'
    client.post.return_value = _response(status=409, text=long_detail)
    with pytest.raises(AccsRegistryError) as exc:
        svc.join(to_ref="agent:a", members=[{"principalRef": "agent:b"}],
                 idempotency_key="k", revision=1)
    assert exc.value.code == "TARGET_TEAM_MISSING"
    assert exc.value.action == RETRY_AFTER_ENSURE
    # 异常消息保持有界，detail 全量保留供断言
    assert len(str(exc.value)) < len(long_detail)


def test_error_code_prefers_json_field_over_incidental_substring():
    # JSON 有 code 字段时以它为准；错误体文本里偶然包含 token 字样不误判。
    # （真实 accs 错误体是 JSON，子串扫描只是非 JSON 响应的退化路径。）
    from agentclaw.community.core.bot_management.services.accs_registry_service import (
        _parse_error_code,
    )

    body = '{"message":"unlike TARGET_TEAM_MISSING this is free text","code":"STALE_CHANGE"}'
    assert _parse_error_code(body) == "STALE_CHANGE"
    assert _parse_error_code("plain TARGET_TEAM_MISSING text") == "TARGET_TEAM_MISSING"
    assert _parse_error_code('{"code":"SOME_OTHER_CODE"}') is None
    assert _parse_error_code(None) is None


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


def test_group_fact_key_includes_route_to_avoid_same_key_different_body():
    # 同组连续换绑到不同目标（DB 秒级时间戳使 revision 相同）不得撞同 key
    # 异内容——from→to 路由参与键；同一事实重试（同成员同路由）同键。
    members = ["app-1", "qc-1"]
    to_a = AccsBotRegistryService.build_group_fact_key(members, "old->a")
    to_b = AccsBotRegistryService.build_group_fact_key(members, "old->b")
    assert to_a != to_b
    assert to_b == AccsBotRegistryService.build_group_fact_key(members, "old->b")


def test_revision_from_timestamp_parses_rows_and_refuses_unparseable():
    rev_dt = AccsBotRegistryService.revision_from_timestamp(
        datetime(2026, 12, 1, tzinfo=timezone.utc)
    )
    assert rev_dt == int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
    rev_iso = AccsBotRegistryService.revision_from_timestamp("2026-12-01T08:30:00Z")
    assert rev_iso > 1764000000000
    # 墙钟降级会产生不可重算/可能后退的版本，宁可拒绝交对账
    with pytest.raises(ValueError):
        AccsBotRegistryService.revision_from_timestamp(None)
    with pytest.raises(ValueError):
        AccsBotRegistryService.revision_from_timestamp("不是时间")


def test_revision_from_timestamp_interprets_naive_values_as_utc():
    # DB 的 DateTime 列普遍不带 tz：naive 值一律按 UTC 解释，跨时区部署的
    # OCB 实例对同一事实派生同一 revision；按进程本地时区解释则相差数小时，
    # accs 的 STALE_CHANGE 判序随之失效。
    aware = AccsBotRegistryService.revision_from_timestamp(
        datetime(2026, 12, 1, tzinfo=timezone.utc)
    )
    assert AccsBotRegistryService.revision_from_timestamp(
        datetime(2026, 12, 1)
    ) == aware
    assert AccsBotRegistryService.revision_from_timestamp(
        "2026-12-01T00:00:00"
    ) == AccsBotRegistryService.revision_from_timestamp("2026-12-01T00:00:00Z")


# ── BotService 挂载点行为 ────────────────────────────────────────────────
DELETED_GMT = "2026-12-01T09:00:00Z"


def _bot_service(accs: MagicMock | None = None) -> BotService:
    svc = BotService.__new__(BotService)
    if accs is not None:
        # 锁存直通：挂载点断言仍按行派生值比较（真实收敛行为另测）
        accs.reserve_revision = MagicMock(side_effect=lambda principals, base: base)
    svc._accs_registry = accs
    svc._template_service = MagicMock()
    svc._repository = MagicMock()
    # retire 挂载从软删后的行读删除时刻（软删会把 gmt_modified 打到当下）
    svc._repository.get_by_id_including_soft_deleted.return_value = {
        "bot_id": "x", "gmt_modified": DELETED_GMT,
    }
    return svc


def test_create_mount_ensures_architect_team_with_owner_member():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_to_accs_registry(
        bot_id="arch-1",
        owner_id="u1",
        ext={"is_domain_bot": True},
        template_config=None,
        log_context="create_bot",
        fact_modified="2026-12-01T00:00:00Z",
    )
    # 主路径经由共享装配口，载荷断言在 service 侧测试覆盖
    accs.ensure_team_for_architect.assert_called_once_with({
        "bot_id": "arch-1",
        "owner_id": "u1",
        "gmt_modified": "2026-12-01T00:00:00Z",
    }, caller_cookie="")


def test_mount_noops_without_touching_accs_when_unconfigured():
    # 未配置（devbox / 未接入部署）：挂载层直接 no-op，不打"已同步"确认日志
    accs = MagicMock()
    accs.is_configured = False
    svc = _bot_service(accs)
    svc._sync_bot_to_accs_registry(
        bot_id="arch-1", owner_id="u1", ext={"is_domain_bot": True},
        template_config=None, log_context="create_bot",
        fact_modified="2026-12-01T00:00:00Z",
    )
    svc._sync_bot_delete_to_accs("app-1", "u1")
    accs.ensure_team.assert_not_called()
    accs.ensure_team_for_architect.assert_not_called()
    accs.join.assert_not_called()
    accs.retire_principal.assert_not_called()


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
        caller_cookie="",
    )


def test_create_mount_skips_bots_outside_the_accs_directory():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_to_accs_registry(
        bot_id="p-1", owner_id="u1", ext={}, template_config={"x": 1},
        log_context="create_bot",
    )
    accs.ensure_team.assert_not_called()
    accs.join.assert_not_called()


def test_delete_mount_retires_with_post_soft_delete_row_revision():
    accs = MagicMock()
    svc = _bot_service(accs)
    for bot_id in ("arch-1", "app-1"):
        svc._sync_bot_delete_to_accs(bot_id, "u1")
    assert [
        c.kwargs["principal_ref"] for c in accs.retire_principal.call_args_list
    ] == ["agent:arch-1", "agent:app-1"]
    # revision 必须来自软删后的行（删除时刻），而非删除前读到的旧值——
    # 旧值可能早于 join/move 已送出的版本，retire 会被 accs 判 STALE_CHANGE
    retirement = accs.retire_principal.call_args.kwargs
    assert retirement["revision"] == AccsBotRegistryService.revision_from_timestamp(
        DELETED_GMT
    )


def test_delete_mount_defers_when_deleted_row_time_unreadable():
    accs = MagicMock()
    svc = _bot_service(accs)
    svc._repository.get_by_id_including_soft_deleted.return_value = {}
    # 行缺 gmt_modified：宁可跳过（欠账转对账），不送不可重算的墙钟版本
    svc._sync_bot_delete_to_accs("app-1", "u1")
    accs.retire_principal.assert_not_called()


def test_delete_mount_skips_default_bot_restart_semantics():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_delete_to_accs("default", "u1")
    accs.retire_principal.assert_not_called()
    # default 直接短路，连行都不读
    svc = _bot_service(accs)
    svc._repository.get_by_id_including_soft_deleted.assert_not_called()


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
        fact_modified="2026-12-01T00:00:00Z",
    )
    accs.join.assert_called_once()
    assert accs.join.call_args.kwargs["to_ref"] == "agent:arch-1"


def test_create_mount_joins_after_ensure_fallback_on_missing_target_team():
    # 工作台的创建回调看不到延迟写入的 is_domain_bot —— 首个应用 Bot 的
    # join 撞 TARGET_TEAM_MISSING 时按架构师行兜底建队并原键重试一次。
    accs = MagicMock()
    accs.is_configured = True
    accs.join.side_effect = [
        AccsRegistryError("join", 409, '{"code":"TARGET_TEAM_MISSING"}'),
        True,
    ]
    svc = _bot_service(accs)
    svc._repository.get_by_id.return_value = {
        "bot_id": "arch-1", "owner_id": "u002", "gmt_modified": DELETED_GMT,
    }
    svc._sync_bot_to_accs_registry(
        bot_id="app-1", owner_id="u1", ext={},
        template_config={"architect_bot_id": "arch-1"}, log_context="create_bot",
        fact_modified="2026-12-01T00:00:00Z",
    )
    ensure_kwargs = accs.ensure_team_for_architect.call_args
    assert ensure_kwargs.args[0] == {
        "bot_id": "arch-1", "owner_id": "u002", "gmt_modified": DELETED_GMT,
    }
    first, second = accs.join.call_args_list
    assert first.kwargs == second.kwargs


# ── update_bot_ext：架构身份确认即建队（工作台延迟打标的开通时点）────────
def _architect_identity_service(accs: MagicMock) -> BotService:
    svc = BotService.__new__(BotService)
    # 锁存直通：挂载点断言仍按行派生值比较
    accs.reserve_revision = MagicMock(side_effect=lambda principals, base: base)
    svc._accs_registry = accs
    svc._template_service = MagicMock()
    svc._repository = MagicMock()
    svc.get_bot = MagicMock(
        return_value={
            "bot_id": "arch-1",
            "owner_id": "u1",
            "ext": {},
            "gmt_modified": DELETED_GMT,
        }
    )
    # 挂载点用 get_by_id_and_owner 复读行时间，复读的是合并后的行
    # （update_by_owner 落库 → 行里带着新打的 is_domain_bot 标记）
    svc._repository.get_by_id_and_owner.return_value = {
        "bot_id": "arch-1",
        "owner_id": "u1",
        "ext": {"is_domain_bot": True},
        "gmt_modified": DELETED_GMT,
    }
    return svc


def test_update_bot_ext_ensures_team_when_architect_identity_confirmed():
    accs = MagicMock()
    svc = _architect_identity_service(accs)
    svc.update_bot_ext("arch-1", "u1", {"is_domain_bot": True})
    ensure_kwargs = accs.ensure_team_for_architect.call_args
    assert ensure_kwargs.args[0] == {
        "bot_id": "arch-1", "owner_id": "u1", "gmt_modified": DELETED_GMT,
    }


def test_update_bot_ext_survives_row_vanishing_after_commit():
    # best-effort 击穿回归：ext 更新已落库后行读不到（软删/竞态），挂载
    # 绝不能把本地已成功的更新报成失败。
    accs = MagicMock()
    svc = _architect_identity_service(accs)
    svc._repository.get_by_id_and_owner.return_value = None
    svc.update_bot_ext("arch-1", "u1", {"is_domain_bot": True})
    svc._repository.update_by_owner.assert_called_once()
    accs.ensure_team_for_architect.assert_not_called()


def test_update_bot_ext_for_plain_bot_leaves_accs_untouched():
    accs = MagicMock()
    svc = _architect_identity_service(accs)
    svc.update_bot_ext("app-1", "u1", {"some_key": "value"})
    accs.ensure_team.assert_not_called()
    accs.ensure_team_for_architect.assert_not_called()
    accs.join.assert_not_called()


# ── 同秒相邻事实：锁存保证送出 revision 严格递增（终态不落旧值）────────────
def test_consecutive_same_second_facts_send_strictly_increasing_revisions():
    # DB 秒级时间戳让 A→B→C 两次 move 与随后的 retire 拿到同一行派生
    # revision；不收敛的话 accs 会把后到的事实判 STALE_CHANGE，终态留在 B。
    # 挂载真实用法 = 先按参与 principal 锁存再送：送出的 Source-Revision
    # 必须严格递增，accs 的终态才能落在 C / 已注销。
    svc, client = _service()
    client.delete.return_value = _response(status=204)
    same_second = AccsBotRegistryService.revision_from_timestamp("2026-12-01T09:00:00Z")
    svc.move(from_ref="agent:A", to_ref="agent:B",
             members=[{"principalRef": "agent:c1"}],
             idempotency_key="k1",
             revision=svc.reserve_revision(["agent:c1"], same_second))
    svc.move(from_ref="agent:B", to_ref="agent:C",
             members=[{"principalRef": "agent:c1"}],
             idempotency_key="k2",
             revision=svc.reserve_revision(["agent:c1"], same_second))
    svc.retire_principal(principal_ref="agent:c1",
                         idempotency_key="k3",
                         revision=svc.reserve_revision(["agent:c1"], same_second))
    move_revs = [
        int(c.kwargs["headers"]["Source-Revision"])
        for c in client.post.call_args_list
    ]
    retire_rev = int(client.delete.call_args.kwargs["headers"]["Source-Revision"])
    assert move_revs[0] == same_second  # 首个事实按行派生值送出
    assert move_revs[1] > move_revs[0]
    assert retire_rev > move_revs[1]


def test_reserve_revision_is_order_stable_and_latched_per_principal():
    svc, _ = _service()
    base = AccsBotRegistryService.revision_from_timestamp("2026-12-01T09:00:00Z")
    # 首个事实按行派生值；同秒相邻事实 +1 递增；同事实重算（重试）同值
    assert svc.reserve_revision(["agent:c1"], base) == base
    assert svc.reserve_revision(["agent:c1"], base) == base + 1
    # 组操作全组共享最大锁存
    group = svc.reserve_revision(["agent:c1", "agent:qc1"], base)
    assert group == base + 2
    assert svc.reserve_revision(["agent:qc1"], base) == base + 3
    assert svc.reserve_revision([], base) == base


# ── caller_cookie 透传（ACE 准入门票，S2S 应用层仍只认 Bearer）────────────
COOKIE = "IAM_TOKEN=abc; ALIPAYBUMNGJSESSIONID=xyz"


def test_ensure_team_propagates_caller_cookie_and_keeps_bearer():
    svc, client = _service()
    svc.ensure_team(
        coordinator_ref="agent:arch-1", member_refs=["human:u1"],
        idempotency_key="k", revision=1, caller_cookie=COOKIE,
    )
    headers = client.post.call_args.kwargs["headers"]
    assert headers["Cookie"] == COOKIE
    assert headers["Authorization"] == "Bearer test-token"


def test_join_and_move_propagate_caller_cookie():
    svc, client = _service()
    svc.join(
        to_ref="agent:arch-1", members=[{"principalRef": "agent:app-1"}],
        idempotency_key="k", revision=1, caller_cookie=COOKIE,
    )
    assert client.post.call_args.kwargs["headers"]["Cookie"] == COOKIE
    svc.move(
        from_ref="agent:arch-1", to_ref="agent:arch-2",
        members=[{"principalRef": "agent:app-1"}],
        idempotency_key="k2", revision=2, caller_cookie=COOKIE,
    )
    assert client.post.call_args.kwargs["headers"]["Cookie"] == COOKIE


def test_ensure_team_for_architect_propagates_caller_cookie():
    svc, client = _service()
    svc.ensure_team_for_architect(
        {"bot_id": "arch-9", "owner_id": "u1", "gmt_modified": "2026-12-01T00:00:00Z"},
        caller_cookie=COOKIE,
    )
    assert client.post.call_args.kwargs["headers"]["Cookie"] == COOKIE


def test_retire_principal_propagates_caller_cookie():
    svc, client = _service()
    svc.retire_principal(
        principal_ref="agent:b", idempotency_key="k", revision=1,
        caller_cookie=COOKIE,
    )
    headers = client.delete.call_args.kwargs["headers"]
    assert headers["Cookie"] == COOKIE
    assert headers["Authorization"] == "Bearer sample"  # cleanup_token 不变


def test_empty_caller_cookie_omits_cookie_header():
    svc, client = _service()
    svc.ensure_team(
        coordinator_ref="agent:arch-1", idempotency_key="k", revision=1,
    )
    assert "Cookie" not in client.post.call_args.kwargs["headers"]
    svc.retire_principal(principal_ref="agent:b", idempotency_key="k", revision=1)
    assert "Cookie" not in client.delete.call_args.kwargs["headers"]
