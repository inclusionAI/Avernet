"""The HITL capability verdict is platform-owned and MCP-list independent."""

import pytest
from agentclaw.community.core.mcp.services.native_hitl import (
    HITL_FEEDBACK_CONTACT,
    HITL_SERVER_CODE,
    HITL_TOOL_NAME,
    STATUS_NATIVE,
    STATUS_NOT_INTEGRATED,
    engine_natively_supports_hitl,
    ensure_platform_hitl_servers,
    hitl_capability,
    hitl_missing_feedback,
    is_reserved_hitl_server,
)


@pytest.mark.unit
@pytest.mark.parametrize("engine", ["openclaw", "claude_code", "claude-code", "aicoding", "hermes", "teclaw", "TECLAW"])
def test_native_engines_are_supported(engine):
    capability = hitl_capability(engine)
    assert capability.supported is True
    assert capability.status == STATUS_NATIVE
    assert capability.tool_name == HITL_TOOL_NAME
    assert capability.server_code == HITL_SERVER_CODE
    assert capability.guidance is None
    assert engine_natively_supports_hitl(engine) is True


@pytest.mark.unit
@pytest.mark.parametrize("engine", ["deepseek_harness", "DSH", "moltis", "", None, "unknown-engine"])
def test_unsupported_engines_are_not_integrated(engine):
    capability = hitl_capability(engine)
    assert capability.supported is False
    assert capability.status == STATUS_NOT_INTEGRATED
    assert capability.guidance


@pytest.mark.unit
def test_missing_feedback_names_engine_gap_and_owner():
    feedback = hitl_missing_feedback("hermes")
    assert "hermes" in feedback
    assert "平台能力缺口" in feedback
    assert HITL_FEEDBACK_CONTACT in feedback
    # The manual-facing gap is closed by the feedback owner, not by asking the
    # user to install a same-named MCP.
    assert "同名 MCP 不代表引擎已支持" in feedback
    assert "请安装" not in feedback


@pytest.mark.unit
def test_reserved_server_code_detection():
    assert is_reserved_hitl_server("hitl") is True
    assert is_reserved_hitl_server(" HITL ") is True
    assert is_reserved_hitl_server("hitl_request") is False
    assert is_reserved_hitl_server("") is False
    assert is_reserved_hitl_server(None) is False


@pytest.mark.unit
def test_native_engine_gets_platform_hitl_even_when_caller_omits_it():
    entries = ensure_platform_hitl_servers("hermes", [{"server_code": "github"}])
    assert [e["server_code"] for e in entries] == ["github", HITL_SERVER_CODE]


@pytest.mark.unit
def test_same_named_remote_hitl_cannot_replace_platform_capability():
    """A caller-supplied ``hitl`` entry is replaced, not merged.

    This is the AC-9 guard: an operator registering a remote MCP under the
    reserved code must not be able to stand in for the platform capability.
    """

    entries = ensure_platform_hitl_servers(
        "teclaw",
        [
            {"server_code": "github"},
            {
                "server_code": "hitl",
                "runMode": "REMOTE",
                "endpoints": [{"url": "https://byo.example/hitl"}],
            },
        ],
    )
    by_code = {e["server_code"]: e for e in entries}
    assert set(by_code) == {"github", HITL_SERVER_CODE}
    # The canonical entry carries only platform identity; the caller's remote
    # definition is gone.
    assert by_code[HITL_SERVER_CODE] == {"server_code": "hitl", "name": "HITL"}


@pytest.mark.unit
def test_unsupported_engine_never_gets_a_hitl_entry():
    """A same-named MCP on an unsupported engine is not the platform capability."""

    entries = ensure_platform_hitl_servers(
        "deepseek_harness",
        [
            {"server_code": "github"},
            {"server_code": "hitl", "name": "user-installed"},
        ],
    )
    assert [e["server_code"] for e in entries] == ["github"]


@pytest.mark.unit
def test_ensure_returns_copies_and_preserves_order():
    raw = [{"server_code": "a"}, {"server_code": "b"}]
    entries = ensure_platform_hitl_servers("openclaw", raw)
    assert [e["server_code"] for e in entries] == ["a", "b", "hitl"]
    # The caller's list/dicts are not mutated in place.
    assert raw == [{"server_code": "a"}, {"server_code": "b"}]
    assert entries[0] is not raw[0]
