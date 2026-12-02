"""AccsBotRegistryService 单测 + BotService 挂载点行为测试。

规格：agentcoding docs/specs/2026-12-01-ocb-accs-lifecycle-sync.md
- 未配置（空 base_url）⇒ 整层跳过，不发请求、不打错误。
- 非 2xx / 网络异常 ⇒ AccsRegistryError，由挂载点 best-effort 捕获。
- sync_grants 的 404 not_registered ⇒ no-op（次序窗口，非欠账）。
"""
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.bot_management.services.accs_registry_service import (
    AccsBotRegistryService,
    AccsRegistryError,
)
from agentclaw.community.core.bot_management.services.bot_service import BotService
from agentclaw.community.di.config import AccsRegistryConfig

CONFIGURED = AccsRegistryConfig(base_url="https://accs.example", token="s2s-token")
PATH_REGISTER = "/internal/bots:register"


def _response(status: int = 200, text: str = "") -> MagicMock:
    response = MagicMock()
    response.status_code = status
    response.text = text
    response.raise_for_status.return_value = None
    if status >= 300:
        import httpx

        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "err", request=MagicMock(), response=response
        )
    return response


def _service(config: AccsRegistryConfig = CONFIGURED, http: MagicMock | None = None):
    client = http or MagicMock()
    client.post.return_value = _response()
    client.put.return_value = _response()
    return AccsBotRegistryService(http_client=client, config=config), client


# ── 未配置：合法形态，整层跳过 ────────────────────────────────────────────
@pytest.mark.parametrize(
    "call",
    [
        lambda svc: svc.register_bot(
            bot_id="b", owner_workno="u", name="n", bot_kind="architect"
        ),
        lambda svc: svc.unregister_bot(bot_id="b", owner_workno="u"),
        lambda svc: svc.rebind_bot(
            bot_id="b",
            from_architect_bot_id="a1",
            to_architect_bot_id="a2",
            target_architect_name="A2",
            target_architect_owner_workno="u",
        ),
        lambda svc: svc.sync_grants(bot_id="b", owner_workno="u", collaborators=[("u2", "member")]),
    ],
)
def test_unconfigured_skips_every_method_without_request(call):
    svc, client = _service(config=AccsRegistryConfig())
    assert call(svc) is False
    client.post.assert_not_called()
    client.put.assert_not_called()


def test_register_posts_the_contract_payload():
    svc, client = _service()
    assert svc.register_bot(
        bot_id="bot-1",
        owner_workno="u001",
        name="应用 Bot",
        bot_kind="application",
        architect_bot_id="arch-1",
        member_role="quality",
        avatar_url="https://a/b.png",
    ) is True
    path, kwargs = client.post.call_args.args, client.post.call_args.kwargs
    assert path[0] == PATH_REGISTER
    payload = kwargs["json"]
    assert payload["botId"] == "bot-1"
    assert payload["ownerRef"] == "human:u001"
    assert payload["botKind"] == "application"
    assert payload["architectBotId"] == "arch-1"
    assert payload["memberRole"] == "quality"
    assert payload["avatarUrl"] == "https://a/b.png"
    # operationKey 必带且每次独立（accs 台账记录一次操作，不承担去重）
    assert payload["operationKey"]
    assert kwargs["headers"]["Authorization"] == "Bearer s2s-token"
    assert payload["schemaVersion"] == 1


def test_unregister_and_rebind_post_atomic_payloads():
    svc, client = _service()
    assert svc.unregister_bot(bot_id="b", owner_workno="u") is True
    assert client.post.call_args.args[0] == "/internal/bots:unregister"

    assert svc.rebind_bot(
        bot_id="app-1",
        from_architect_bot_id="arch-old",
        to_architect_bot_id="arch-new",
        target_architect_name="新架构",
        target_architect_owner_workno="u2",
        child_bot_ids=["qc-1"],
    ) is True
    payload = client.post.call_args.kwargs["json"]
    assert payload["fromArchitectBotId"] == "arch-old"
    assert payload["toArchitectBotId"] == "arch-new"
    assert payload["childBotIds"] == ["qc-1"]
    assert payload["targetArchitect"] == {"name": "新架构", "ownerRef": "human:u2"}


def test_sync_grants_maps_admin_member_and_falls_back_on_unknown_role():
    svc, client = _service()
    assert svc.sync_grants(
        bot_id="b",
        owner_workno="u",
        collaborators=[("u1", "admin"), ("u2", "member"), ("u3", "stranger")],
    ) is True
    path, kwargs = client.put.call_args.args, client.put.call_args.kwargs
    assert path[0] == "/internal/bots/b/grants"
    assert kwargs["json"]["grants"] == [
        {"principalRef": "human:u1", "canView": True, "canInvoke": True, "canManage": True},
        {"principalRef": "human:u2", "canView": True, "canInvoke": True, "canManage": False},
        {"principalRef": "human:u3", "canView": True, "canInvoke": True, "canManage": False},
    ]


def test_sync_grants_treats_not_registered_as_noop_not_a_debt():
    svc, client = _service()
    client.put.return_value = _response(status=404, text='{"code":"not_registered"}')
    assert svc.sync_grants(bot_id="b", owner_workno="u", collaborators=[]) is False


def test_non_2xx_raises_registry_error_with_status_and_body():
    svc, client = _service()
    client.post.return_value = _response(status=409, text='{"message":"owner mismatch"}')
    with pytest.raises(AccsRegistryError) as exc:
        svc.register_bot(bot_id="b", owner_workno="u", name="n", bot_kind="architect")
    assert exc.value.status == 409
    assert "owner mismatch" in exc.value.detail


# ── BotService 挂载点行为 ────────────────────────────────────────────────
def _bot_service(accs: MagicMock | None = None) -> BotService:
    svc = BotService.__new__(BotService)
    svc._accs_registry = accs
    svc._template_service = MagicMock()
    return svc


def test_create_mount_registers_architect_bot():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_to_accs_registry(
        bot_id="arch-1",
        owner_id="u1",
        bot_name="架构",
        ext={"is_domain_bot": True},
        template_config=None,
        log_context="create_bot",
    )
    accs.register_bot.assert_called_once_with(
        bot_id="arch-1", owner_workno="u1", name="架构",
        bot_kind="architect", architect_bot_id=None, avatar_url=None,
    )


def test_create_mount_registers_application_bot_with_architect():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_to_accs_registry(
        bot_id="app-1",
        owner_id="u1",
        bot_name="应用",
        ext={},
        template_config={"architect_bot_id": "arch-1"},
        log_context="create_bot",
    )
    accs.register_bot.assert_called_once_with(
        bot_id="app-1", owner_workno="u1", name="应用",
        bot_kind="application", architect_bot_id="arch-1", avatar_url=None,
    )


def test_create_mount_skips_bots_outside_the_accs_directory():
    accs = MagicMock()
    _bot_service(accs)._sync_bot_to_accs_registry(
        bot_id="p-1", owner_id="u1", bot_name="普通", ext={}, template_config={"x": 1},
        log_context="create_bot",
    )
    accs.register_bot.assert_not_called()


def test_mount_swallows_accs_failures_and_missing_client(monkeypatch):
    accs = MagicMock()
    accs.register_bot.side_effect = AccsRegistryError("register_bot", 503, "down")
    # accs 故障绝不阻断主流程
    _bot_service(accs)._sync_bot_to_accs_registry(
        bot_id="arch-1", owner_id="u1", bot_name="n",
        ext={"is_domain_bot": True}, template_config=None, log_context="create_bot",
    )
    _bot_service(accs)._sync_bot_delete_to_accs("arch-1", "u1")
    accs.unregister_bot.side_effect = AccsRegistryError("unregister_bot", 503, "down")
    _bot_service(accs)._sync_bot_delete_to_accs("arch-1", "u1")
    # 无客户端（未注入）＝ no-op
    _bot_service()._sync_bot_delete_to_accs("arch-1", "u1")


def test_reentry_mount_resolves_architect_from_persisted_template():
    accs = MagicMock()
    svc = _bot_service(accs)
    svc._template_service.get_template.return_value = {
        "ext": {"architect_bot_id": "arch-1"}
    }
    svc._sync_bot_to_accs_registry(
        bot_id="app-1", owner_id="u1", bot_name="应用", ext={}, template_config=None,
        log_context="create_bot.reentry",
    )
    accs.register_bot.assert_called_once_with(
        bot_id="app-1", owner_workno="u1", name="应用",
        bot_kind="application", architect_bot_id="arch-1", avatar_url=None,
    )
