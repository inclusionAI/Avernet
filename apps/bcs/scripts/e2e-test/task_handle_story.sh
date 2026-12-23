#!/usr/bin/env bash
# Exercise Manager/Worker task controls through an isolated instance of the same BCS binary.
E2E_TESTS_STORIES+=(story_manager_worker_task_handles)

story_manager_worker_task_handles() {
    info "Story: Manager/Worker task lifecycle, status, cancellation and timeouts"
    local result=0
    # Task lookup returns unknown beyond TASK_HANDLE_HISTORY_LIMIT deliveries.
    # Do not clear shared history or relax the probe's not_found assertions.
    python3 "$SCRIPT_DIR/task_handle_story.py" \
        --binary "${BCS_BIN:-$SCRIPT_DIR/../../target/debug/bcs}" || result=$?
    assert_eq "Task controls preserve lifecycle outcomes and delivery references" "$result" "0"
}
