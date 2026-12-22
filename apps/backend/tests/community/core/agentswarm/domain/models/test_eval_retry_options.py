"""The eval retry budget: per-run knobs, their defaults, and their caps.

The retry cap and the retry leg's deadline are the run's own contract, so they
follow the same resolve-with-clamp shape as ``bot_chat_timeout_seconds``: the
deployment value is the fallback, a request may override it, and the wire cap
bounds what a request can ask for.
"""
from __future__ import annotations

import pytest

from agentclaw.community.core.agentswarm.config.settings import (
    AgentSwarmExecutorConfig,
)
from agentclaw.community.core.agentswarm.domain.models import (
    WIRE_ANSWER_JUDGE_RETRY_TIMEOUT_CAP,
    WIRE_ANSWER_JUDGE_MAX_RETRIES_CAP,
    RunOptions,
)

# The deployment defaults the design fixed: a retry revises an answer, so it
# gets less time than a first attempt; five retries is a ceiling, not an
# expectation.
DEFAULT_RETRY_SECONDS = 600.0
DEFAULT_RETRIES = 5


def _executor() -> AgentSwarmExecutorConfig:
    return AgentSwarmExecutorConfig()


def test_executor_defaults_match_the_design():
    cfg = _executor()
    assert cfg.answer_judge_retry_timeout_seconds == DEFAULT_RETRY_SECONDS
    assert cfg.answer_judge_max_retries == DEFAULT_RETRIES


def test_absent_options_fall_back_to_the_deployment_values():
    opts = RunOptions()
    cfg = _executor()
    assert opts.resolved_answer_judge_retry_timeout(
        cfg.answer_judge_retry_timeout_seconds) == DEFAULT_RETRY_SECONDS
    assert opts.resolved_answer_judge_max_retries(cfg.answer_judge_max_retries) == DEFAULT_RETRIES


def test_a_run_may_lower_its_retry_cap():
    assert RunOptions(answer_judge_max_retries=1).resolved_answer_judge_max_retries(5) == 1
    # Zero is meaningful: it turns the retry off rather than being floored to 1.
    assert RunOptions(answer_judge_max_retries=0).resolved_answer_judge_max_retries(5) == 0


def test_the_cap_is_clamped_to_the_wire_maximum():
    opts = RunOptions(answer_judge_max_retries=WIRE_ANSWER_JUDGE_MAX_RETRIES_CAP + 1)
    assert opts.resolved_answer_judge_max_retries(5) == WIRE_ANSWER_JUDGE_MAX_RETRIES_CAP


def test_the_retry_deadline_is_clamped_and_floor_is_positive():
    over = RunOptions(answer_judge_retry_timeout_seconds=(
        WIRE_ANSWER_JUDGE_RETRY_TIMEOUT_CAP + 1))
    assert over.resolved_answer_judge_retry_timeout(600.0) == (
        WIRE_ANSWER_JUDGE_RETRY_TIMEOUT_CAP)
    # A zero or negative leg would make the loop unreachable, so the floor
    # mirrors the chat-timeout resolver rather than passing it through.
    tiny = RunOptions(answer_judge_retry_timeout_seconds=0)
    assert tiny.resolved_answer_judge_retry_timeout(600.0) == 1.0


def test_a_requested_retry_deadline_overrides_the_default():
    opts = RunOptions(answer_judge_retry_timeout_seconds=300.0)
    assert opts.resolved_answer_judge_retry_timeout(600.0) == 300.0


@pytest.mark.parametrize("field", ["answer_judge_max_retries",
                                   "answer_judge_retry_timeout_seconds"])
def test_both_options_survive_the_metadata_round_trip(field):
    # The run row keeps the resolved options; a reload must not lose them or
    # the loop would silently revert to the deployment default mid-run.
    class _Md:
        def __init__(self) -> None:
            self.extend: dict[str, str] = {}

    value = 0 if field == "answer_judge_max_retries" else 300.0
    opts = RunOptions(**{field: value})
    md = _Md()
    opts.to_metadata(md)
    assert RunOptions.from_metadata(md) == opts

class TestAgentFailurePolicyResolution:
    """Two layers, one closed set, and a typo that never widens tolerance."""

    def test_absent_takes_the_deployment_value(self):
        opts = RunOptions()
        assert opts.resolved_agent_failure_policy("continue") == "continue"
        assert opts.resolved_agent_failure_policy("fail_run") == "fail_run"

    def test_a_recognised_run_value_wins(self):
        assert RunOptions(
            agent_failure_policy="fail_run"
        ).resolved_agent_failure_policy("continue") == "fail_run"
        assert RunOptions(
            agent_failure_policy="continue"
        ).resolved_agent_failure_policy("fail_run") == "continue"

    def test_an_unrecognised_run_value_never_falls_to_the_deployment(self):
        # "Could not read" must not equal "named nothing": falling through
        # would let a typo inherit the tolerant default.
        for raw in ("Dunno", "Continues", "failrun", "true"):
            assert RunOptions(
                agent_failure_policy=raw
            ).resolved_agent_failure_policy("continue") == "fail_run", raw

    def test_an_unrecognised_deployment_value_never_resolves_to_continue(self):
        for raw in ("nonsense", "", None):
            assert RunOptions().resolved_agent_failure_policy(raw) == "fail_run", raw

    def test_a_garbage_value_survives_the_metadata_round_trip(self):
        # Normalising at read time would erase the difference between "no
        # policy named" and "a policy this build cannot read", and those two
        # resolve to opposite policies.
        class _Md:
            def __init__(self) -> None:
                self.extend: dict[str, str] = {}

        opts = RunOptions(agent_failure_policy="Continuee")
        md = _Md()
        opts.to_metadata(md)

        back = RunOptions.from_metadata(md)
        assert back.agent_failure_policy == "Continuee"
        assert back.resolved_agent_failure_policy("continue") == "fail_run"

    def test_a_recognised_value_survives_the_round_trip(self):
        class _Md:
            def __init__(self) -> None:
                self.extend: dict[str, str] = {}

        opts = RunOptions(agent_failure_policy="fail_run")
        md = _Md()
        opts.to_metadata(md)
        assert RunOptions.from_metadata(md) == opts


class TestAnswerJudgeEnabledMetadata:
    """The flag is stored as text; reading it must not conflate states."""

    def test_text_values_are_read(self):
        from agentclaw.community.core.agentswarm.domain.models.enums import (
            RunOptions,
        )

        class _Md:
            def __init__(self, v): self.extend = {"agentswarm.options.answer_judge_enabled": v}

        for raw, expected in (("true", True), ("false", False), ("1", True),
                              ("0", False), ("On", True), ("off", False)):
            assert RunOptions.from_metadata(_Md(raw)).answer_judge_enabled is expected, raw

    def test_unreadable_or_absent_means_inherit_not_disable(self):
        # "could not read" must not equal "turned off": falling back to the
        # deployment value keeps an unknown string from silently skipping the
        # judge on a run that expected it.
        from agentclaw.community.core.agentswarm.domain.models.enums import (
            RunOptions,
        )

        class _Md:
            def __init__(self, v): self.extend = {"agentswarm.options.answer_judge_enabled": v}

        for raw in ("maybe", "", "2"):
            assert RunOptions.from_metadata(_Md(raw)).answer_judge_enabled is None, raw
        assert RunOptions.from_metadata(type("M", (), {"extend": {}})()).answer_judge_enabled is None

    def test_a_bool_value_is_kept_as_is(self):
        from agentclaw.community.core.agentswarm.domain.models.enums import (
            RunOptions,
        )

        class _Md:
            def __init__(self, v): self.extend = {"agentswarm.options.answer_judge_enabled": v}

        assert RunOptions.from_metadata(_Md(True)).answer_judge_enabled is True
        assert RunOptions.from_metadata(_Md(False)).answer_judge_enabled is False
