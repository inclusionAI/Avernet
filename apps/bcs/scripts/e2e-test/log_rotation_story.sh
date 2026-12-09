#!/usr/bin/env bash
# Isolated production BCS processes, preserving the coverage runner's profile path.
E2E_TESTS_STORIES+=(story_log_rotation)

story_log_rotation() {
    info "Story: stale active logs roll at writer creation across restarts"
    local result=0
    python3 "$SCRIPT_DIR/log_rotation_story.py" \
        --binary "${BCS_BIN:-$SCRIPT_DIR/../../target/debug/bcs}" || result=$?
    assert_eq "Stale active logs rotate at creation; current-period logs append untouched" "$result" "0"
}
