#!/usr/bin/env bash
# Isolated production BCS process, preserving the coverage runner's profile path.
E2E_TESTS_STORIES+=(story_queue_admission_invalidation)

story_queue_admission_invalidation() {
    info "Story: a deterministic admission rejection releases only truly unused runs"
    local result=0
    python3 "$SCRIPT_DIR/queue_admission_invalidation_story.py" \
        --binary "${BCS_BIN:-$SCRIPT_DIR/../../target/debug/bcs}" || result=$?
    assert_eq "Exhausted-sequence admission refuses and releases without duplicating work" "$result" "0"
}
