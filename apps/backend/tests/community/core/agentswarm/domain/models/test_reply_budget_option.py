"""The swarm reply-token budget: deployment default, per-run override, wire cap."""
from __future__ import annotations

from agentclaw.community.core.agentswarm.config.settings import (
    DEFAULT_LLM_MAX_TOKENS, LlmConfig,
)
from agentclaw.community.core.agentswarm.domain.models import (
    WIRE_MAX_TOKENS_CAP, RequestMetadata, RunOptions,
)


def test_deployment_default_leaves_room_for_a_full_reply():
    # The reply is the whole decision (analysis + JSON); 4K truncated it.
    assert LlmConfig().max_tokens == DEFAULT_LLM_MAX_TOKENS == 32768


def test_absent_option_falls_back_to_the_deployment_value():
    assert RunOptions().resolved_max_tokens(8192) == 8192


def test_a_run_may_widen_or_tighten_its_reply_budget():
    assert RunOptions(max_tokens=131072).resolved_max_tokens(32768) == 131072
    assert RunOptions(max_tokens=2048).resolved_max_tokens(32768) == 2048


def test_the_cap_is_clamped_to_the_wire_maximum():
    opts = RunOptions(max_tokens=WIRE_MAX_TOKENS_CAP + 1)
    assert opts.resolved_max_tokens(32768) == WIRE_MAX_TOKENS_CAP


def test_the_option_survives_the_metadata_round_trip():
    md = RequestMetadata()
    RunOptions(max_tokens=65536).to_metadata(md)
    assert RunOptions.from_metadata(md).resolved_max_tokens(32768) == 65536
