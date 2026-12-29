#!/bin/bash
# e2e.sh — BCS E2E Test Runner (Local Mode)
#
# Prerequisites:
#   BCS must be running with the 5 demo bots onboarded. The standard way is to
#   start BCS + bots via singlebox with the default 5bots_profile:
#
#     ./singlebox/singlebox.sh start bcs_bots
#
#   This onboards 5 bots (CEO / 产品经理 / 研发 / 验证 / 客服), which e2e
#   resolves by name (see BOT_*_ID defaults in common.sh).
#   Override the BCS endpoint with BCS_API_BASE_URL if it is not on
#   http://127.0.0.1:21000.
#
# Usage:
#   ./e2e.sh                  # Run all tests
#   ./e2e.sh -t stories       # Run user-story E2E tests
#   ./e2e.sh -l               # List available tests
#   ./e2e.sh --skip-setup     # Skip BCS health check and ensure-human
#   ./e2e.sh --help           # Show usage

set +x # Credentials are passed between helpers, never trace expanded arguments.
set -euo pipefail

# Explicit deployment contracts. Never infer expectations from a response.
case "${BCS_E2E_SECRET_ORIGIN:-loopback}" in loopback|remote) ;; *) echo "Invalid BCS_E2E_SECRET_ORIGIN" >&2; exit 2 ;; esac
case "${BCS_E2E_AGENT_VERIFIER:-absent}" in absent|present) ;; *) echo "Invalid BCS_E2E_AGENT_VERIFIER" >&2; exit 2 ;; esac
case "${BCS_E2E_CHAT_ENGINE:-mock}" in mock|live) ;; *) echo "Invalid BCS_E2E_CHAT_ENGINE" >&2; exit 2 ;; esac
if [[ -n ${BCS_E2E_EXT_BOT_UUID:-} && ! $BCS_E2E_EXT_BOT_UUID =~ ^bot_[0-9a-f]{8}$ ]]; then
    echo 'Invalid BCS_E2E_EXT_BOT_UUID' >&2
    exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Source shared library
source "$SCRIPT_DIR/common.sh"
source "$SCRIPT_DIR/bot_fixture.sh"
bot_fixture_install_traps

# Pair the two Principal key aliases exactly as the launchers do, so client
# stories (recent-activity / invitation / provider managers) sign against the
# same key the launched BCS verifies, even when this dispatch runs detached
# from the launcher environment or only the new secret alias is set.
source "$SCRIPT_DIR/../local_principal_env.sh" || exit $?
bcs_resolve_local_principal_env || exit $?

# ============================================================================
# Parse Arguments
# ============================================================================

SELECTED_SUITES=()
SKIP_SETUP=false
LIST_ONLY=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        -t|--test)
            shift
            while [[ $# -gt 0 && ! "$1" =~ ^- ]]; do
                SELECTED_SUITES+=("$1")
                shift
            done
            ;;
        -l|--list)
            LIST_ONLY=true
            shift
            ;;
        --skip-setup)
            SKIP_SETUP=true
            shift
            ;;
        --help|-h)
            echo "Usage: $0 [options]"
            echo ""
            echo "Options:"
            echo "  -t <suite...>    Run specific test suites (stories, edge_permission, register)"
            echo "  -l, --list       List available tests"
            echo "  --skip-setup     Skip BCS health check and ensure-human"
            echo "  --help           Show this help"
            echo ""
            echo "Examples:"
            echo "  $0                # Run all tests"
            echo "  $0 -t stories     # Run user-story tests"
            exit 0
            ;;
        *)
            echo "Unknown option: $1"
            exit 1
            ;;
    esac
done

# ============================================================================
# Source Test Suites
# ============================================================================

source "$SCRIPT_DIR/group.sh"
source "$SCRIPT_DIR/friends.sh"
source "$SCRIPT_DIR/cli.sh"
source "$SCRIPT_DIR/actor.sh"
source "$SCRIPT_DIR/register.sh"
source "$SCRIPT_DIR/stories.sh"
source "$SCRIPT_DIR/authority.sh"
source "$SCRIPT_DIR/owner_friend_roster_story.sh"
source "$SCRIPT_DIR/provider_scope_story.sh"
source "$SCRIPT_DIR/provider_managers_story.sh"
source "$SCRIPT_DIR/directed_edges_story.sh"
source "$SCRIPT_DIR/a2a_story.sh"
source "$SCRIPT_DIR/cli-stories.sh"
source "$SCRIPT_DIR/cli_error_paths_story.sh"
source "$SCRIPT_DIR/collaboration_draft_story.sh"
source "$SCRIPT_DIR/fixed_loop_story.sh"
source "$SCRIPT_DIR/run_node_lifecycle_story.sh"
source "$SCRIPT_DIR/caller_identity_story.sh"
source "$SCRIPT_DIR/session_files.sh"
source "$SCRIPT_DIR/session_owner_story.sh"
source "$SCRIPT_DIR/session_management_edges_story.sh"
source "$SCRIPT_DIR/session_lock_retry_story.sh"
source "$SCRIPT_DIR/recent_activity_sort_story.sh"
source "$SCRIPT_DIR/invitation_story.sh"
source "$SCRIPT_DIR/queued_message_cancellation_story.sh"
source "$SCRIPT_DIR/queued_target_failure_story.sh"
source "$SCRIPT_DIR/task_handle_story.sh"
source "$SCRIPT_DIR/service_policy_story.sh"
source "$SCRIPT_DIR/group_card_story.sh"
source "$SCRIPT_DIR/fuse_cards_story.sh"
source "$SCRIPT_DIR/agentcard_generation_story.sh"
source "$SCRIPT_DIR/delivery_fault_isolation_story.sh"
source "$SCRIPT_DIR/log_rotation_story.sh"
source "$SCRIPT_DIR/caller_config_storage_story.sh"
source "$SCRIPT_DIR/edge_permission.sh"

story_v1_http_tracing() {
    local result=0
    uv run --script "$SCRIPT_DIR/v1_http_tracing_story.py" \
        "${BCS_BIN:-$SCRIPT_DIR/../../target/debug/bcs}" || result=$?
    assert_eq "V1 response trace IDs match the exported HTTP server spans" "$result" "0"
}
E2E_TESTS_STORIES+=(story_v1_http_tracing)

# Both registration paths share parent identity while each child keeps its own
# credential and lifecycle. Run through the live server used by Singlebox.
story_provider_operator_manages_subbots() {
    info "Story: provider operator registers, authenticates, and retires sibling Bots"
    local result=0
    python3 "$SCRIPT_DIR/agentpass_subbots_story.py" \
        --base-url "$BCS_API_BASE_URL" --human "$BCS_MOCK_USER_ID" || result=$?
    assert_eq "subbots registration and runtime identity journey" "$result" "0"
}

E2E_TESTS_STORIES+=("story_provider_operator_manages_subbots")

# Bot streaming-slot ownership contract over the live bot WebSocket: a live
# occupant is never displaced and its slot survives refused duplicates.
story_bot_stream_slot_ownership() {
    info "Story: duplicate bot.connect and same-token live reconnect keep the streaming slot contract"
    local result=0
    python3 "$SCRIPT_DIR/bot_stream_slot_story.py" \
        --base-url "$BCS_API_BASE_URL" --human "$BCS_MOCK_USER_ID" || result=$?
    assert_eq "bot streaming-slot ownership journey" "$result" "0"
}

E2E_TESTS_STORIES+=(story_bot_stream_slot_ownership)

story_chat_a2a_gray_policy() {
    info "Story: operators hot-update and clear the chat A2A gray rollout lists"
    local result=0
    python3 "$SCRIPT_DIR/chat_a2a_gray_policy_story.py" \
        --base-url "$BCS_API_BASE_URL" --human "$BCS_MOCK_USER_ID" || result=$?
    assert_eq "chat A2A gray policy operator journey" "$result" "0"
}

E2E_TESTS_STORIES+=(story_chat_a2a_gray_policy)

# Keep isolated Worker coverage in the BCS story phase, so both split and
# standalone coverage runs finish this producer before aggregating profiles.
if [[ "${BCS_E2E_WORKER_COVERAGE:-0}" == 1 ]]; then
    story_gateway_worker_coverage() {
        local result=0
        PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover \
            -s "$SCRIPT_DIR/../ci/tests" -p test_worker_e2e.py || result=$?
        assert_eq "Worker coverage harness regressions" "$result" "0"
        result=0
        bash "$SCRIPT_DIR/../worker_e2e_coverage.sh" || result=$?
        assert_eq "Gateway and Worker live-process coverage" "$result" "0"
    }
    E2E_TESTS_STORIES+=("story_gateway_worker_coverage")
fi

# ============================================================================
# Collect All Tests (Bash 3.2 compatible — no associative arrays)
# ============================================================================

ALL_SUITES=(stories edge_permission register)
ALL_TESTS=()

for test_name in "${E2E_TESTS_STORIES[@]}"; do
    ALL_TESTS+=("stories:$test_name")
done

for test_name in "${E2E_TESTS_EDGE_PERMISSION[@]}"; do
    ALL_TESTS+=("edge_permission:$test_name")
done

for test_name in "${E2E_TESTS_REGISTER[@]}"; do
    ALL_TESTS+=("register:$test_name")
done

# ============================================================================
# List Mode
# ============================================================================

if [ "$LIST_ONLY" = true ]; then
    echo "Available test suites:"
    echo "  stories:"
    for test_name in "${E2E_TESTS_STORIES[@]}"; do
        echo "    - $test_name"
    done
    echo "  edge_permission:"
    for test_name in "${E2E_TESTS_EDGE_PERMISSION[@]}"; do
        echo "    - $test_name"
    done
    echo "  register:"
    for test_name in "${E2E_TESTS_REGISTER[@]}"; do
        echo "    - $test_name"
    done
    exit 0
fi

# ============================================================================
# Filter Tests by Selected Suites
# ============================================================================

RUN_TESTS=()

if [ ${#SELECTED_SUITES[@]} -eq 0 ]; then
    RUN_TESTS=("${ALL_TESTS[@]}")
else
    for selected in "${SELECTED_SUITES[@]}"; do
        for entry in "${ALL_TESTS[@]}"; do
            suite="${entry%%:*}"
            if [ "$suite" = "$selected" ]; then
                RUN_TESTS+=("$entry")
            fi
        done
    done
fi

if [ ${#RUN_TESTS[@]} -eq 0 ]; then
    fail "No tests matched. Available suites: ${ALL_SUITES[*]}"
    exit 1
fi

# ============================================================================
# Setup
# ============================================================================

echo ""
info "BCS E2E Test Runner"
info "==================="

if [ "$SKIP_SETUP" = false ]; then
    wait_for_health || exit 2
    ensure_human || exit 2
    resolve_all_bot_uuids || exit 2
else
    info "Skipping setup (--skip-setup)"
    resolve_all_bot_uuids || exit 2
fi

# Registration alone does not use groups and must not delete existing ones.
# The BCS enforces a per-driver active-group cap; without this, repeated e2e
# runs accumulate groups and `POST /groups` starts returning 400.
# Clean CEO (default driver) and PM (CLI group tests driver) to ensure a clean state.
for entry in "${RUN_TESTS[@]}"; do
    [[ ${entry%%:*} == register ]] && continue
    cleanup_driver_groups "$BOT_CEO_UUID"
    cleanup_driver_groups "$BOT_PM_UUID"
    break
done

# ============================================================================
# Run Tests
# ============================================================================

START_TIME=$(date +%s)

echo ""
info "Running ${#RUN_TESTS[@]} test(s)..."

for entry in "${RUN_TESTS[@]}"; do
    suite="${entry%%:*}"
    test_name="${entry#*:}"
    echo ""
    info "[$suite] $test_name"
    bot_fixture_begin "$test_name"
    failures_before=$TESTS_FAILED
    if $test_name; then
        : # test function handles its own assertions
    else
        if [[ "$TESTS_FAILED" -eq "$failures_before" ]]; then
            fail "$test_name exited without recording an assertion failure"
            TESTS_FAILED=$((TESTS_FAILED + 1))
            TESTS_TOTAL=$((TESTS_TOTAL + 1))
        else
            warn "$test_name stopped after a failed assertion"
        fi
    fi
    # Cleanup records failures in the suite counters; continue with later cases.
    bot_fixture_end || :
done

END_TIME=$(date +%s)
ELAPSED=$((END_TIME - START_TIME))

# ============================================================================
# Summary
# ============================================================================

echo ""
summary
info "Time: ${ELAPSED}s"

if [ "$TESTS_FAILED" -gt 0 ]; then
    exit 1
elif [ "$TESTS_TOTAL" -eq 0 ]; then
    warn "No tests were run"
    exit 1
else
    exit 0
fi
