"""``a2a_supported`` projection to BCN register / onboard payloads.

Rule: only the ``openclaw`` engine reports ``a2a_supported=True``; every other
engine (and a missing engine) reports ``False``. The rule lives in
``bcn_engine_capabilities.resolve_bcn_a2a_supported``; the transport keeps
``None`` as "omit the key" so legacy callers send the historical payload.

Per-lifecycle call sites (create / start / BaaS restart / Aicoding restart
preparation / desktop / update sync / collaboration repair) are asserted in
their own suites with both an openclaw and a non-openclaw engine.
"""

from unittest.mock import Mock, patch

import httpx
import pytest

from agentclaw.community.core.bot_management.bcn_engine_capabilities import (
    resolve_bcn_a2a_supported,
)
from agentclaw.community.core.bot_management.services.bcn_service import BcnService
from agentclaw.community.di.config import BcnConfig
from agentclaw.community.plugin_api.http_client import HttpClient
from tests.community.core.bot_management.services.test_bot_avatar_sync import (
    _make_bot_service,
)

_ENV_PATCH = (
    "agentclaw.community.core.bot_management.services.bcn_service.get_current_env"
)


def _response(body: dict, path: str) -> httpx.Response:
    return httpx.Response(
        200, json=body, request=httpx.Request("POST", f"https://example.com{path}")
    )


@pytest.mark.parametrize(
    "engine, expected",
    [
        ("openclaw", True),
        (" OpenClaw ", True),
        ("claude_code", False),
        ("aicoding", False),
        ("teclaw", False),
        ("hermes", False),
        ("openclaw_like", False),
        ("", False),
        (None, False),
    ],
)
def test_resolve_bcn_a2a_supported(engine, expected):
    assert resolve_bcn_a2a_supported(engine) is expected


class TestOnboardBotA2aPayload:
    def _service(self) -> tuple[BcnService, Mock]:
        http = Mock(spec=HttpClient)
        http.post.return_value = _response(
            {"bot_uuid": "b:e", "onboarded": True, "name": "N"}, "/admin/bots/onboard"
        )
        return BcnService(http), http

    @pytest.mark.parametrize("supported", [True, False])
    def test_onboard_sends_explicit_value(self, supported):
        service, http = self._service()

        service.onboard_bot("b:e", "N", "D", a2a_supported=supported)

        assert http.post.call_args.kwargs["json"]["a2a_supported"] is supported
        assert http.post.call_count == 1

    def test_onboard_omitted_value_sends_no_key(self):
        service, http = self._service()

        service.onboard_bot("b:e", "N", "D")

        assert http.post.call_args.kwargs["json"] == {
            "bot_id": "b:e",
            "name": "N",
            "summary": "D",
        }

    @pytest.mark.parametrize("summary", ["", " \t\n"])
    def test_opted_in_blank_summary_is_omitted_to_keep_bcs_summary(self, summary):
        # BCS preserves explicit summary bytes once opted in; omitting a blank
        # summary keeps the legacy "blank keeps the existing summary" rule.
        service, http = self._service()

        service.onboard_bot("b:e", "N", summary, a2a_supported=True)

        assert http.post.call_args.kwargs["json"] == {
            "bot_id": "b:e",
            "name": "N",
            "a2a_supported": True,
        }

    @pytest.mark.parametrize("supported", [False, None])
    def test_blank_summary_without_opt_in_is_sent_unchanged(self, supported):
        service, http = self._service()

        service.onboard_bot("b:e", "N", "", a2a_supported=supported)

        assert http.post.call_args.kwargs["json"]["summary"] == ""


class TestRegisterProviderBotA2aPayload:
    def _service(self) -> tuple[BcnService, Mock]:
        http = Mock(spec=HttpClient)
        http.post.return_value = _response(
            {"bot_uuid": "u1", "provider_id": "prv_e", "provider_bot_ref": "b:100000"},
            "/providers/prv_e/bots",
        )
        service = BcnService(
            http,
            config=BcnConfig(provider_id="prv_e", provider_admin_token="test-bcn-token"),
        )
        return service, http

    @pytest.mark.parametrize("supported", [True, False])
    @patch(_ENV_PATCH, return_value="pre")
    def test_register_sends_explicit_value(self, _env, supported):
        service, http = self._service()

        service.register_provider_bot(
            teamclaw_bot_uuid="b",
            owner_workno="100000",
            name="Bot",
            summary="s",
            a2a_supported=supported,
        )

        assert http.post.call_args.kwargs["json"]["a2a_supported"] is supported
        assert http.post.call_count == 1

    @patch(_ENV_PATCH, return_value="pre")
    def test_register_omitted_value_sends_no_key(self, _env):
        service, http = self._service()

        service.register_provider_bot(
            teamclaw_bot_uuid="b", owner_workno="100000", name="Bot", summary="s"
        )

        assert "a2a_supported" not in http.post.call_args.kwargs["json"]

    @pytest.mark.parametrize(
        "summary, supported, sends_summary",
        [
            ("", True, False),
            (" \t\n", True, False),
            ("s", True, True),
            ("", False, True),
            ("", None, True),
        ],
    )
    @patch(_ENV_PATCH, return_value="pre")
    def test_register_blank_summary_omitted_only_when_opted_in(
        self, _env, summary, supported, sends_summary
    ):
        # BCS re-registration with the opt-in overwrites the stored summary
        # with any explicit value, so a blank one is left out.
        service, http = self._service()

        service.register_provider_bot(
            teamclaw_bot_uuid="b",
            owner_workno="100000",
            name="Bot",
            summary=summary,
            a2a_supported=supported,
        )

        payload = http.post.call_args.kwargs["json"]
        assert ("summary" in payload) is sends_summary
        if sends_summary:
            assert payload["summary"] == summary

    @patch(_ENV_PATCH, return_value="dev")
    def test_register_dev_skip_is_unchanged(self, _env):
        http = Mock(spec=HttpClient)
        service = BcnService(http, config=BcnConfig())

        result = service.register_provider_bot(
            teamclaw_bot_uuid="b",
            owner_workno="100000",
            name="Bot",
            summary="s",
            a2a_supported=True,
        )

        assert result["skipped"] is True
        http.post.assert_not_called()


class TestRegisterHelperA2aBoundary:
    def _service(self) -> tuple:
        bcn = Mock()
        bcn.register_provider_bot.return_value = {"bot_uuid": "u1"}
        service = _make_bot_service(bcn_service=bcn)
        service.update_bot_ext = Mock()
        return service, bcn

    @pytest.mark.parametrize("supported", [True, False])
    def test_helper_forwards_value(self, supported):
        service, bcn = self._service()

        service._register_bot_to_bcn_as_provider(
            bot_id="bot",
            user_id="u1",
            owner_workno="u1",
            bot_name="Name",
            bot_summary="",
            respect_drm=False,
            a2a_supported=supported,
        )

        assert bcn.register_provider_bot.call_args.kwargs["a2a_supported"] is supported

    def test_helper_omits_value_when_none(self):
        service, bcn = self._service()

        service._register_bot_to_bcn_as_provider(
            bot_id="bot",
            user_id="u1",
            owner_workno="u1",
            bot_name="Name",
            bot_summary="",
            respect_drm=False,
        )

        assert "a2a_supported" not in bcn.register_provider_bot.call_args.kwargs
