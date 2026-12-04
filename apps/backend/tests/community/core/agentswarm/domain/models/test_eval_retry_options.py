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
    WIRE_EVAL_RETRY_CHAT_TIMEOUT_CAP,
    WIRE_MAX_EVAL_RETRIES_CAP,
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
    assert cfg.eval_retry_chat_timeout_seconds == DEFAULT_RETRY_SECONDS
    assert cfg.max_eval_retries == DEFAULT_RETRIES


def test_absent_options_fall_back_to_the_deployment_values():
    opts = RunOptions()
    cfg = _executor()
    assert opts.resolved_eval_retry_chat_timeout(
        cfg.eval_retry_chat_timeout_seconds) == DEFAULT_RETRY_SECONDS
    assert opts.resolved_max_eval_retries(cfg.max_eval_retries) == DEFAULT_RETRIES


def test_a_run_may_lower_its_retry_cap():
    assert RunOptions(max_eval_retries=1).resolved_max_eval_retries(5) == 1
    # Zero is meaningful: it turns the retry off rather than being floored to 1.
    assert RunOptions(max_eval_retries=0).resolved_max_eval_retries(5) == 0


def test_the_cap_is_clamped_to_the_wire_maximum():
    opts = RunOptions(max_eval_retries=WIRE_MAX_EVAL_RETRIES_CAP + 1)
    assert opts.resolved_max_eval_retries(5) == WIRE_MAX_EVAL_RETRIES_CAP


def test_the_retry_deadline_is_clamped_and_floor_is_positive():
    over = RunOptions(eval_retry_chat_timeout_seconds=(
        WIRE_EVAL_RETRY_CHAT_TIMEOUT_CAP + 1))
    assert over.resolved_eval_retry_chat_timeout(600.0) == (
        WIRE_EVAL_RETRY_CHAT_TIMEOUT_CAP)
    # A zero or negative leg would make the loop unreachable, so the floor
    # mirrors the chat-timeout resolver rather than passing it through.
    tiny = RunOptions(eval_retry_chat_timeout_seconds=0)
    assert tiny.resolved_eval_retry_chat_timeout(600.0) == 1.0


def test_a_requested_retry_deadline_overrides_the_default():
    opts = RunOptions(eval_retry_chat_timeout_seconds=300.0)
    assert opts.resolved_eval_retry_chat_timeout(600.0) == 300.0


@pytest.mark.parametrize("field", ["max_eval_retries",
                                   "eval_retry_chat_timeout_seconds"])
def test_both_options_survive_the_metadata_round_trip(field):
    # The run row keeps the resolved options; a reload must not lose them or
    # the loop would silently revert to the deployment default mid-run.
    class _Md:
        def __init__(self) -> None:
            self.extend: dict[str, str] = {}

    value = 0 if field == "max_eval_retries" else 300.0
    opts = RunOptions(**{field: value})
    md = _Md()
    opts.to_metadata(md)
    assert RunOptions.from_metadata(md) == opts