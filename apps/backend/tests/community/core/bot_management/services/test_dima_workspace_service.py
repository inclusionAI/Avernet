"""Tests for WorkspaceHostingClient.query_staff_department and WorkspaceHostingService.create_workspace_for_bot.

Covers:
- WorkspaceHostingClient.query_staff_department: 正常查询、API 返回失败、网络异常、data 为字符串
- WorkspaceHostingClient.query_staff_department 快速失败：专用短超时 + 无重试 session
- WorkspaceHostingClient.__init__: 直接读部署 overlay 给定的 aixcore_base_url
- WorkspaceHostingService.create_workspace_for_bot: 动态查询 department_id、查询失败兜底、
  已有 dima_space_id 跳过创建
"""
from __future__ import annotations

import dataclasses
import json
from unittest.mock import MagicMock

import requests
from injector import Injector, InstanceProvider, singleton

import pytest

from agentclaw.community.core.bot_management.services.aicoding.workspace_hosting_client import WorkspaceHostingClient
from agentclaw.community.core.bot_management.services.aicoding.workspace_hosting_service import (
    WorkspaceHostingService,
    _DEFAULT_DEPARTMENT_ID,
)
from agentclaw.community.di.config import WorkspaceHostingConfig


# ── Helpers ─────────────────────────────────────────────────────────────


# Test-only synthetic admin staff IDs — NOT real employee numbers (placeholder
# ids only). They mirror the *shape* of the corp list supplied at runtime via
# application-prod.yaml -> dima.admin_member_staff_ids, so tests can assert the
# wiring without leaking real staff ids. Real ids never live in this repo's
# source or tests.
_TEST_ADMIN_MEMBER_STAFF_IDS = (
    "100001", "100002", "100003", "100004", "100005",
    "100006", "100007", "100008", "100009", "100010", "100011",
)


def _make_config(
    *,
    aixcore_base_url: str = "https://aixcore.teamclaw.com",
    admin_member_staff_ids: tuple[str, ...] = _TEST_ADMIN_MEMBER_STAFF_IDS,
) -> WorkspaceHostingConfig:
    """Build a WorkspaceHostingConfig with sensible test defaults."""
    return WorkspaceHostingConfig(
        base_url="https://devapi.teamclaw.com",
        access_key="test-ak-12345",
        access_secret="0123456789ABCDEF",  # 16 chars for AES
        tenant="test",
        timeout=10,
        aixcore_base_url=aixcore_base_url,
        admin_member_staff_ids=admin_member_staff_ids,
    )


def _make_dima_client(config: WorkspaceHostingConfig | None = None) -> WorkspaceHostingClient:
    """Build a WorkspaceHostingClient through its real DI constructor.

    Wires ``WorkspaceHostingConfig`` into an ``Injector`` so the client's
    ``@inject __init__`` runs normally (no ``object.__new__``). After
    construction the real ``requests.Session`` objects are swapped for
    ``MagicMock``s purely as offline isolation for client-side unit tests
    (this does not bypass DI — the constructor already executed via the
    injector).

    The main ``session`` and the staff-info ``staff_info_session`` get
    SEPARATE mocks: production routes the staff-info call through the
    dedicated no-retry session, so independent mocks make a session mix-up
    observable — each path's stubs and asserts target the session that
    really carries it.
    """
    cfg = config or _make_config()
    injector = Injector()
    injector.binder.bind(WorkspaceHostingConfig, InstanceProvider(cfg), scope=singleton)
    injector.binder.bind(WorkspaceHostingClient, to=WorkspaceHostingClient, scope=singleton)
    client = injector.get(WorkspaceHostingClient)
    client.session = MagicMock()
    client.staff_info_session = MagicMock()
    return client


def _make_workspace_service(
    client: WorkspaceHostingClient | None = None,
    config: WorkspaceHostingConfig | None = None,
) -> WorkspaceHostingService:
    """Build a WorkspaceHostingService through its real DI constructor.

    The ``@inject __init__`` is driven by an ``Injector`` so the service is
    wired to ``client`` + ``config`` via proper DI instead of ``object.__new__``.
    """
    hosting_config = config or _make_config()
    # Keep the client config consistent with the service config when no explicit
    # client is given: build a client from the same config.
    hosting_client = client or _make_dima_client(hosting_config)
    injector = Injector()
    injector.binder.bind(WorkspaceHostingConfig, InstanceProvider(hosting_config), scope=singleton)
    injector.binder.bind(WorkspaceHostingClient, InstanceProvider(hosting_client), scope=singleton)
    injector.binder.bind(WorkspaceHostingService, to=WorkspaceHostingService, scope=singleton)
    return injector.get(WorkspaceHostingService)

# ── WorkspaceHostingClient.__init__ aixcore host ────────────────────────────────


class TestWorkspaceHostingClientInitAixcoreHost:
    """WorkspaceHostingClient.__init__ 直接读部署 overlay 给定的 aixcore_base_url。"""

    @pytest.mark.parametrize("env", ["prod", "pre", "dev"])
    def test_every_env_uses_the_configured_aixcore_base_url(self, monkeypatch, env):
        monkeypatch.setenv("SERVER_ENV", env)
        cfg = _make_config(aixcore_base_url="https://aixcore.teamclaw.com")
        client = WorkspaceHostingClient(cfg)
        assert client.aixcore_base_url == "https://aixcore.teamclaw.com"

    def test_strips_trailing_slash(self):
        cfg = _make_config(aixcore_base_url="https://aixcore.teamclaw.com/")
        client = WorkspaceHostingClient(cfg)
        assert not client.aixcore_base_url.endswith("/")

    def test_config_has_no_legacy_env_suffixed_field(self):
        """Guard: ``aixcore_base_url_pre`` is gone for good (SOFAPy 1.3 overlays)."""
        fields = {f.name for f in dataclasses.fields(WorkspaceHostingConfig)}
        assert "aixcore_base_url_pre" not in fields
        assert "aixcore_base_url" in fields


# ── WorkspaceHostingClient.query_staff_department ────────────────────────────────────


class TestQueryStaffDepartment:
    """WorkspaceHostingClient.query_staff_department 查询员工部门。"""

    def test_success_returns_dept_no(self):
        client = _make_dima_client()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "success": True,
            "data": {
                "deptNo": "F4858",
                "deptName": "蚂蚁集团-大安全-大安全技术部",
                "name": "张三",
            },
            "errorCode": 0,
            "errorMsg": "",
        }
        client.staff_info_session.request.return_value = mock_response

        result = client.query_staff_department("100000")

        assert result == "F4858"
        client.staff_info_session.request.assert_called_once()
        call_kwargs = client.staff_info_session.request.call_args[1]
        assert call_kwargs["method"] == "POST"
        assert "/api/staffInfo/queryEmpInfo" in call_kwargs["url"]
        assert call_kwargs["json"] == {"workNo": "100000"}

    def test_api_returns_failure_returns_none(self):
        client = _make_dima_client()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "success": False,
            "errorCode": 404,
            "errorMsg": "User not found",
        }
        client.staff_info_session.request.return_value = mock_response

        result = client.query_staff_department("999999")

        assert result is None

    def test_network_exception_returns_none(self):
        client = _make_dima_client()
        client.staff_info_session.request.side_effect = Exception("Connection refused")

        result = client.query_staff_department("100000")

        assert result is None

    def test_data_is_json_string_parses_correctly(self):
        """API 返回的 data 字段是 JSON 字符串而非 dict 时也能正确解析。"""
        client = _make_dima_client()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "success": True,
            "data": json.dumps({"deptNo": "D1234", "name": "李四"}),
        }
        client.staff_info_session.request.return_value = mock_response

        result = client.query_staff_department("123456")

        assert result == "D1234"

    def test_missing_dept_no_returns_none(self):
        """API 返回成功但 data 中没有 deptNo 字段。"""
        client = _make_dima_client()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "success": True,
            "data": {"name": "王五", "deptName": "某部门"},
        }
        client.staff_info_session.request.return_value = mock_response

        result = client.query_staff_department("123456")

        assert result is None

    def test_empty_data_returns_none(self):
        """API 返回成功但 data 为空 dict。"""
        client = _make_dima_client()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "success": True,
            "data": {},
        }
        client.staff_info_session.request.return_value = mock_response

        result = client.query_staff_department("123456")

        assert result is None

    def test_uses_aixcore_base_url(self):
        """确认请求 URL 使用 aixcore_base_url 而非 base_url。"""
        client = _make_dima_client()
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "success": True,
            "data": {"deptNo": "F4858"},
        }
        client.staff_info_session.request.return_value = mock_response
        client.aixcore_base_url = "https://custom-aixcore.example.com"

        client.query_staff_department("100000")

        call_kwargs = client.staff_info_session.request.call_args[1]
        assert call_kwargs["url"] == "https://custom-aixcore.example.com/api/staffInfo/queryEmpInfo"


# ── WorkspaceHostingClient.query_staff_department 快速失败 ─────────────────


class TestQueryStaffDepartmentFastFail:
    """query_staff_department 是有兜底的辅助调用，必须快速失败：
    不复用主 API 的 30s 超时，也不走带重试的 session —— 锁定版 urllib3（2.7.0）
    对 POST 只重放连接错误（连接被拒/连接超时），连接错误重试会把阻塞成倍放大；
    read 超时则单次抛出，不再重放。
    """

    def _real_client(self, **config_overrides) -> WorkspaceHostingClient:
        # Reuse the shared test-config helper; only the main-API timeout differs
        # (30s here mirrors production, _make_config default is 10) so the
        # staff-info bounds can be asserted independently of it.
        cfg = dataclasses.replace(_make_config(), timeout=30, **config_overrides)
        injector = Injector()
        injector.binder.bind(WorkspaceHostingConfig, InstanceProvider(cfg), scope=singleton)
        injector.binder.bind(WorkspaceHostingClient, to=WorkspaceHostingClient, scope=singleton)
        return injector.get(WorkspaceHostingClient)

    def test_config_default_staff_info_timeout_is_short(self):
        assert WorkspaceHostingConfig().staff_info_timeout == 5.0

    def test_staff_info_timeout_independent_of_main_timeout(self):
        client = self._real_client()

        assert client.timeout == 30
        assert client.staff_info_timeout == 5.0

    def test_staff_info_timeout_tunable_via_config(self):
        client = self._real_client(staff_info_timeout=1.5)

        assert client.staff_info_timeout == 1.5

    def test_call_uses_dedicated_session_and_short_timeout(self):
        """请求走专用 staff_info_session，携带显式 (connect, read) 短超时；主 API session 不参与。"""
        client = self._real_client()
        client.session = MagicMock()
        client.staff_info_session = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = {"success": True, "data": {"deptNo": "F4858"}}
        client.staff_info_session.request.return_value = mock_response

        result = client.query_staff_department("100000")

        assert result == "F4858"
        client.staff_info_session.request.assert_called_once()
        call_kwargs = client.staff_info_session.request.call_args[1]
        assert call_kwargs["timeout"] == (5.0, 5.0)
        assert call_kwargs["method"] == "POST"
        assert "/api/staffInfo/queryEmpInfo" in call_kwargs["url"]
        assert call_kwargs["json"] == {"workNo": "100000"}
        # 主 API（带重试）的 session 不得承载这一辅助调用。
        client.session.request.assert_not_called()

    def test_staff_info_timeout_tuple_tracks_overlay_tuning(self):
        """(connect, read) 元组的两段都跟随 dima.staff_info_timeout overlay 调整。"""
        client = self._real_client(staff_info_timeout=1.5)
        client.session = MagicMock()
        client.staff_info_session = MagicMock()
        mock_response = MagicMock()
        mock_response.json.return_value = {"success": True, "data": {"deptNo": "F4858"}}
        client.staff_info_session.request.return_value = mock_response

        assert client.query_staff_department("100000") == "F4858"
        call_kwargs = client.staff_info_session.request.call_args[1]
        assert call_kwargs["timeout"] == (1.5, 1.5)

    def test_staff_info_session_has_no_retry_adapter(self):
        """挂死的 aixcore 主机只失败一次、快速失败：专用 session 无重试；
        主 API session 的重试行为保持不变（回归保护）。"""
        client = self._real_client()
        staff_adapter = client.staff_info_session.get_adapter("https://aixcore.teamclaw.com/x")
        main_adapter = client.session.get_adapter("https://devapi.teamclaw.com/x")

        assert staff_adapter.max_retries.total == 0
        assert not staff_adapter.max_retries.read
        assert main_adapter.max_retries.total == 3

    def test_read_timeout_returns_none(self):
        """read 超时（线上观测到的故障形态）走既有兜底：返回 None，不抛出。"""
        client = self._real_client()
        client.session = MagicMock()
        client.staff_info_session = MagicMock()
        client.staff_info_session.request.side_effect = requests.exceptions.ReadTimeout(
            "HTTPSConnectionPool(host='aixcore.teamclaw.com', port=443): "
            "Read timed out. (read timeout=5.0)"
        )

        assert client.query_staff_department("100000") is None


# ── WorkspaceHostingService.create_workspace_for_bot ────────────────────────


class TestCreateWorkspaceForBot:
    """WorkspaceHostingService.create_workspace_for_bot 动态查询 department_id。"""

    def test_queries_department_and_creates_workspace(self):
        """正常流程：查询部门 → 创建空间 → 返回 workspace_id。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(return_value={
            "success": True,
            "data": {"workspaceId": "WS001"},
        })
        svc = _make_workspace_service(client)

        template_config = {}
        result = svc.create_workspace_for_bot(
            staff_id="100000",
            bot_id="bot_001",
            bot_name="TestBot",
            template_config=template_config,
        )

        assert result == "WS001"
        assert template_config["dima_space_id"] == "WS001"
        client.query_staff_department.assert_called_once_with("100000")
        client.create_workspace.assert_called_once_with(
            staff_id="100000",
            workspace_name="TestBot_bot_001",
            department_id="D9999",
            workspace_desc="Workspace for bot bot_001",
        )

    def test_falls_back_to_default_when_query_fails(self):
        """查询部门失败时，使用默认兜底值 _DEFAULT_DEPARTMENT_ID。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock(return_value=None)
        client.create_workspace = MagicMock(return_value={
            "success": True,
            "data": {"workspaceId": "WS002"},
        })
        svc = _make_workspace_service(client)

        template_config = {}
        result = svc.create_workspace_for_bot(
            staff_id="100000",
            bot_id="bot_002",
            bot_name="TestBot",
            template_config=template_config,
        )

        assert result == "WS002"
        client.create_workspace.assert_called_once()
        call_kwargs = client.create_workspace.call_args[1]
        assert call_kwargs["department_id"] == _DEFAULT_DEPARTMENT_ID

    def test_falls_back_to_default_when_query_returns_empty_string(self):
        """查询部门返回空字符串时，使用默认兜底值。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock(return_value="")
        client.create_workspace = MagicMock(return_value={
            "success": True,
            "data": {"workspaceId": "WS003"},
        })
        svc = _make_workspace_service(client)

        template_config = {}
        result = svc.create_workspace_for_bot(
            staff_id="100000",
            bot_id="bot_003",
            bot_name="TestBot",
            template_config=template_config,
        )

        assert result == "WS003"
        call_kwargs = client.create_workspace.call_args[1]
        assert call_kwargs["department_id"] == _DEFAULT_DEPARTMENT_ID

    def test_skips_creation_when_dima_space_id_exists(self):
        """template_config 中已有 dima_space_id 时，跳过创建。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock()
        client.create_workspace = MagicMock()
        svc = _make_workspace_service(client)

        template_config = {"dima_space_id": "EXISTING_WS"}
        result = svc.create_workspace_for_bot(
            staff_id="100000",
            bot_id="bot_004",
            bot_name="TestBot",
            template_config=template_config,
        )

        assert result == "EXISTING_WS"
        client.query_staff_department.assert_not_called()
        client.create_workspace.assert_not_called()

    def test_returns_none_when_create_workspace_raises(self):
        """create_workspace 抛异常时返回 None。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(side_effect=Exception("API error"))
        svc = _make_workspace_service(client)

        result = svc.create_workspace_for_bot(
            staff_id="100000",
            bot_id="bot_005",
            bot_name="TestBot",
        )

        assert result is None

    def test_no_template_config_does_not_crash(self):
        """不传 template_config 时不会崩溃。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(return_value={
            "success": True,
            "data": {"workspaceId": "WS006"},
        })
        svc = _make_workspace_service(client)

        result = svc.create_workspace_for_bot(
            staff_id="100000",
            bot_id="bot_006",
            bot_name="TestBot",
        )

        assert result == "WS006"

    def test_default_department_id_is_52146(self):
        """确认兜底默认部门 ID 为 52146。"""
        assert _DEFAULT_DEPARTMENT_ID == "52146"

    def test_workspace_name_format(self):
        """确认 workspace_name 格式为 {bot_name}_{bot_id}。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(return_value={
            "success": True,
            "data": {"workspaceId": "WS007"},
        })
        svc = _make_workspace_service(client)

        svc.create_workspace_for_bot(
            staff_id="100000",
            bot_id="20260601_abc123",
            bot_name="我的Bot",
        )

        call_kwargs = client.create_workspace.call_args[1]
        assert call_kwargs["workspace_name"] == "我的Bot_20260601_abc123"

    def test_swallows_exception_by_default(self):
        """默认 raise_on_failure=False：DIMA 报错 → 返回 None，不抛。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(side_effect=Exception(
            "DIMA API error [ARK_RS_530013001]: 空间名称已经被占用"
        ))
        svc = _make_workspace_service(client)

        result = svc.create_workspace_for_bot(
            staff_id="100000", bot_id="bot_dup", bot_name="DupBot",
        )

        assert result is None

    def test_raises_when_raise_on_failure_true(self):
        """raise_on_failure=True：DIMA 原异常透传，调用方可拿到错误码与消息。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(side_effect=Exception(
            "DIMA API error [ARK_RS_530013001]: 空间名称【DupBot_bot_dup】已经被占用"
        ))
        svc = _make_workspace_service(client)

        with pytest.raises(Exception) as exc_info:
            svc.create_workspace_for_bot(
                staff_id="100000",
                bot_id="bot_dup",
                bot_name="DupBot",
                raise_on_failure=True,
            )

        assert "ARK_RS_530013001" in str(exc_info.value)
        assert "已经被占用" in str(exc_info.value)



# ── addMembers（临时本地改动）：新增管理员调用 ────────────────────────────


class TestAddAdminMembersClient:
    """WorkspaceHostingClient.add_admin_members：透传 addMembers 接口。"""

    def test_add_admin_members_builds_admin_payload(self):
        """verify body: targetType=WORKSPACE / targetId / roleId=ADMIN / memberStaffIds。
        走 _make_request(POST)，固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定固定"""
        client = _make_dima_client()
        client._make_request = MagicMock(return_value={"success": True})

        result = client.add_admin_members(
            staff_id="100000",
            workspace_id="WS001",
            member_staff_ids=["100001", "100002"],
        )

        assert result == {"success": True}
        client._make_request.assert_called_once()
        args, kwargs = client._make_request.call_args
        assert args[0] == "POST"
        assert args[1] == "/arkcooprod/openapi/role/member/addMembers"
        assert args[2] == "100000"  # staff_id
        assert kwargs["params"] == {"staffId": "100000"}
        assert kwargs["data"] == {
            "targetType": "WORKSPACE",
            "targetId": "WS001",
            "roleId": "ADMIN",
            "memberStaffIds": ["100001", "100002"],
        }
        assert kwargs["allow_empty_data"] is True

    def test_add_admin_members_returns_make_request_result(self):
        """透传 _make_request 返回值，不额外解析。"""
        client = _make_dima_client()
        client._make_request = MagicMock(return_value={"success": True, "code": "ARK_RS_100000200"})

        result = client.add_admin_members(
            staff_id="200001", workspace_id="W23001000283", member_staff_ids=["100001"],
        )

        assert result == {"success": True, "code": "ARK_RS_100000200"}

    def test_add_admin_members_propagates_make_request_error(self):
        """_make_request 抛异常时透传（由 service 层吞/抛）。"""
        client = _make_dima_client()
        client._make_request = MagicMock(side_effect=Exception("DIMA API error [ARK_RS_310011405]"))

        with pytest.raises(Exception) as exc_info:
            client.add_admin_members(
                staff_id="100000", workspace_id="WS001", member_staff_ids=["100001"],
            )

        assert "ARK_RS_310011405" in str(exc_info.value)


# ── create_workspace_for_bot：新增 add_admin_members 联动分支 ────────────────


class TestCreateWorkspaceThenAddAdmins:
    """workspace 创建成功后自动加管理员（工号来源于注入配置，源码不内置）。"""

    def test_calls_add_admin_members_with_config_members_after_creation(self):
        """创建成功 → 用配置 admin_member_staff_ids 调 add_admin_members，返回 workspace_id。"""
        config = _make_config()
        client = _make_dima_client(config)
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(return_value={
            "success": True, "data": {"workspaceId": "WS001"},
        })
        client.add_admin_members = MagicMock(return_value={"success": True})
        svc = _make_workspace_service(client, config)

        template_config = {}
        result = svc.create_workspace_for_bot(
            staff_id="100000", bot_id="bot_001", bot_name="TestBot",
            template_config=template_config,
        )

        assert result == "WS001"
        assert template_config["dima_space_id"] == "WS001"
        client.add_admin_members.assert_called_once_with(
            staff_id="100000",
            workspace_id="WS001",
            member_staff_ids=list(_TEST_ADMIN_MEMBER_STAFF_IDS),
        )

    def test_uses_config_admin_member_staff_ids_not_hardcoded(self):
        """service 不再内置工号常量；管理员列表完全取自注入的 config。"""
        custom_ids = ("000001", "000002", "000003")
        config = _make_config(admin_member_staff_ids=custom_ids)
        client = _make_dima_client(config)
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(return_value={
            "success": True, "data": {"workspaceId": "WS001"},
        })
        client.add_admin_members = MagicMock(return_value={"success": True})
        svc = _make_workspace_service(client, config)

        svc.create_workspace_for_bot(
            staff_id="100000", bot_id="bot_001", bot_name="TestBot",
            template_config={},
        )

        client.add_admin_members.assert_called_once_with(
            staff_id="100000",
            workspace_id="WS001",
            member_staff_ids=list(custom_ids),
        )

    def test_no_admin_ids_skips_add_admins(self):
        """配置 admin_member_staff_ids 为空（community/默认构建）时不调 add_admin_members。"""
        config = _make_config(admin_member_staff_ids=())
        client = _make_dima_client(config)
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(return_value={
            "success": True, "data": {"workspaceId": "WS001"},
        })
        client.add_admin_members = MagicMock()
        svc = _make_workspace_service(client, config)

        result = svc.create_workspace_for_bot(
            staff_id="100000", bot_id="bot_001", bot_name="TestBot",
            template_config={},
        )

        assert result == "WS001"
        client.add_admin_members.assert_not_called()

    def test_service_module_has_no_hardcoded_admin_constant(self):
        """安全约束：workspace_hosting_service 源码不得内置员工工号常量。"""
        import inspect

        from agentclaw.community.core.bot_management.services.aicoding import (
            workspace_hosting_service as svc_mod,
        )

        src = inspect.getsource(svc_mod)
        # service 源码不得出现任何工号常量。这里用合成工号自检：合成工号不应
        # 出现在 service 源码中；若出现，说明 service 又内置了工号常量（数据泄露）。
        for leaked in _TEST_ADMIN_MEMBER_STAFF_IDS:
            assert leaked not in src, f"工号 {leaked} 仍被硬编码在 service 源码中"
        # 变量名也不再存在（避免遗留引用残留敏感数据）。
        assert not hasattr(svc_mod, "_FIXED_ADMIN_MEMBERS")

    def test_add_admin_members_failure_does_not_block_bot_creation(self):
        """add_admin_members 失败（ADMIN 无权场景 ARK_RS_310011405）只记 warning，
        仍正常返回 workspace_id（不加管理员不应让创建 bot 失败）。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(return_value={
            "success": True, "data": {"workspaceId": "WS001"},
        })
        client.add_admin_members = MagicMock(side_effect=Exception(
            "DIMA API error [ARK_RS_310011405]: 本操作【添加管理员】需要【空间管理员】方可进行"
        ))
        svc = _make_workspace_service(client)

        template_config = {}
        result = svc.create_workspace_for_bot(
            staff_id="100000", bot_id="bot_001", bot_name="TestBot",
            template_config=template_config,
        )

        # workspace 创建成功，dima_space_id 已落，加管理员失败不影响结果
        assert result == "WS001"
        assert template_config["dima_space_id"] == "WS001"
        client.add_admin_members.assert_called_once()

    def test_skips_add_admins_when_dima_space_id_already_exists(self):
        """已有 dima_space_id 跳过创建时，也不调 add_admin_members。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock()
        client.create_workspace = MagicMock()
        client.add_admin_members = MagicMock()
        svc = _make_workspace_service(client)

        result = svc.create_workspace_for_bot(
            staff_id="100000", bot_id="bot_004", bot_name="TestBot",
            template_config={"dima_space_id": "EXISTING_WS"},
        )

        assert result == "EXISTING_WS"
        client.add_admin_members.assert_not_called()

    def test_skips_add_admins_when_no_workspace_id(self):
        """create_workspace 未返回 workspace_id 时不调 add_admin_members。"""
        client = _make_dima_client()
        client.query_staff_department = MagicMock(return_value="D9999")
        client.create_workspace = MagicMock(return_value={"success": True, "data": {}})
        client.add_admin_members = MagicMock()
        svc = _make_workspace_service(client)

        svc.create_workspace_for_bot(
            staff_id="100000", bot_id="bot_005", bot_name="TestBot",
        )

        client.add_admin_members.assert_not_called()

    def test_read_timeout_chains_to_default_department_and_successful_create(self):
        """端到端串联断言：staff-info 读超时 → query 返回 None → 回落默认部门
        → 仍成功创建空间。真实 DI service + 真实 client 代码路径，仅替换
        transport（staff-info session 抛 ReadTimeout，主 session 应答成功）；
        fail-fast 时长经 staff-info 调用的显式 (connect, read) 短超时断言。"""
        client = _make_dima_client()

        # staff-info 专用 session：真实 query_staff_department 会在该调用上
        # 观测到 read 超时（线上故障形态）并走兜底返回 None。
        staff_session = MagicMock()
        staff_session.request.side_effect = requests.exceptions.ReadTimeout(
            "HTTPSConnectionPool(host='aixcore.teamclaw.com', port=443): "
            "Read timed out. (read timeout=5.0)"
        )
        # 主 API session：create_workspace（以及后续 add_admin_members）应答成功。
        create_session = MagicMock()
        create_response = MagicMock()
        create_response.status_code = 200
        create_response.json.return_value = {
            "success": True,
            "data": {"workspaceId": "WS-CHAIN"},
        }
        create_session.request.return_value = create_response
        client.staff_info_session = staff_session
        client.session = create_session

        svc = _make_workspace_service(client)

        template_config = {}
        result = svc.create_workspace_for_bot(
            staff_id="100000",
            bot_id="bot_chain",
            bot_name="ChainBot",
            template_config=template_config,
        )

        # 串联结果：建空间成功且空间号写入 template_config
        assert result == "WS-CHAIN"
        assert template_config["dima_space_id"] == "WS-CHAIN"

        # 串联链第一段：真实 query 调用带显式 (connect, read) 短超时（fail-fast）
        staff_session.request.assert_called_once()
        staff_kwargs = staff_session.request.call_args[1]
        assert staff_kwargs["timeout"] == (5.0, 5.0)
        assert staff_kwargs["url"] == "https://aixcore.teamclaw.com/api/staffInfo/queryEmpInfo"

        # 串联链第二段：create 请求体回落到默认部门 52146
        create_kwargs = create_session.request.call_args_list[0][1]
        create_payload = json.loads(create_kwargs["data"])
        assert create_payload["departmentId"] == _DEFAULT_DEPARTMENT_ID
        assert create_payload["name"] == "ChainBot_bot_chain"
