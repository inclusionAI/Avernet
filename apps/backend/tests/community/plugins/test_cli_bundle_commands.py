"""BaaS command transport keeps signed URLs out of command text and errors."""

from unittest.mock import Mock

import httpx
import pytest

from agentclaw.community.plugins.cli_bundle import BaasCliBundleCommands

URL = "https://objects.example.test/bundle?signature=example"
COMMAND = "python3 -c 'print(42)'"
PATH = "/api/v1/bots/test-tenant/verify-runtime/execute-command"


def test_commands_reuse_the_runtime_affinity_and_discard_environment_echo():
    http = Mock()
    commands = BaasCliBundleCommands(http, "test-tenant")
    http.post.return_value = httpx.Response(
        200,
        request=httpx.Request("POST", "https://runtime.example.test" + PATH),
        json={
            "code": 0,
            "data": {"stdout": "uploaded", "exit_code": 0, "env": {"URL": URL}},
        },
    )

    result = commands.execute_command(
        "verify-runtime",
        COMMAND,
        affinity="one-pack",
        timeout_seconds=300,
        env={"URL": URL},
    )

    http.post.assert_called_once_with(
        PATH,
        params={"device_affinity": "one-pack"},
        timeout=310,
        json={"cmd": COMMAND, "timeout_seconds": 300, "env": {"URL": URL}},
    )
    assert result.stdout == "uploaded"
    assert URL not in repr(result)


def test_transport_failure_does_not_reveal_signed_url():
    http = Mock()
    commands = BaasCliBundleCommands(http, "test-tenant")
    http.post.side_effect = RuntimeError(URL)

    with pytest.raises(RuntimeError, match="^CLI bundle command failed$"):
        commands.execute_command(
            "verify-runtime",
            COMMAND,
            affinity="one-pack",
            timeout_seconds=300,
            env={"URL": URL},
        )
