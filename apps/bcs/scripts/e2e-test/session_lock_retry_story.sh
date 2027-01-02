#!/usr/bin/env bash
# Live-stack coverage for the session insert's rollback-confirmed lock-wait
# retry: an external write lock on the SQLite database makes the session
# insert fail its BEGIN, the store retries exactly once after the wrapper
# confirms the rollback, and creation recovers once the lock lifts.
E2E_TESTS_STORIES+=(story_session_lock_wait_retry)

story_session_lock_wait_retry() {
    info "Story: session create retries a rollback-confirmed SQLite lock wait and recovers"
    local result=0
    python3 "$SCRIPT_DIR/session_lock_retry_story.py" \
        --base-url "$BCS_API_BASE_URL" \
        --human "$BCS_MOCK_USER_ID" \
        --bcs-log "${BCS_LOG:-}" || result=$?
    assert_eq "Session lock-wait retry contract holds on the live stack" "$result" "0"
}
