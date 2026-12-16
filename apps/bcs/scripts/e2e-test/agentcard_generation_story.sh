#!/usr/bin/env bash

E2E_TESTS_STORIES+=(story_agentcard_generation)

story_agentcard_generation() {
    info "Story: Bot profiles generate explicit-source AgentCards and Provider backfill"
    local result=0
    python3 "$SCRIPT_DIR/agentcard_generation_story.py" \
        --binary "${BCS_BIN:-$SCRIPT_DIR/../../target/debug/bcs}" || result=$?
    assert_eq "AgentCard generation, explicit-source priority, and Provider backfill journey" "$result" "0"
}
