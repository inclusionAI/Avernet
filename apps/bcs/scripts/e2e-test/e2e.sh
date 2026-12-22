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

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Source shared library
source "$SCRIPT_DIR/common.sh"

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
            echo "  -t <suite...>    Run specific test suites (stories)"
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
source "$SCRIPT_DIR/tri_account_group_story.sh"
source "$SCRIPT_DIR/authority.sh"
source "$SCRIPT_DIR/provider_scope_story.sh"
source "$SCRIPT_DIR/cli-stories.sh"
source "$SCRIPT_DIR/collaboration_draft_story.sh"
source "$SCRIPT_DIR/fixed_loop_story.sh"
source "$SCRIPT_DIR/session_files.sh"
source "$SCRIPT_DIR/session_owner_story.sh"
source "$SCRIPT_DIR/service_policy_story.sh"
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

# ============================================================================
# Collect All Tests (Bash 3.2 compatible — no associative arrays)
# ============================================================================

ALL_SUITES=(stories edge_permission)
ALL_TESTS=()

for test_name in "${E2E_TESTS_STORIES[@]}"; do
    ALL_TESTS+=("stories:$test_name")
done

for test_name in "${E2E_TESTS_EDGE_PERMISSION[@]}"; do
    ALL_TESTS+=("edge_permission:$test_name")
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

# Resident means suite-scoped, even when the whole Singlebox is disposable.
# Never purge unrelated groups on a reused box. Dedicated reset is opt-in.
resident_ids=("$BOT_CEO_UUID" "$BOT_PM_UUID" "$BOT_ENG_UUID" "$BOT_QA_UUID" "$BOT_CS_UUID")
for i in "${!resident_ids[@]}"; do
    for ((j=0; j<i; ++j)); do
        if [[ "${resident_ids[i]%%:*}" == "${resident_ids[j]%%:*}" ]]; then
            fail "Two resident roles resolved to the same Bot"; exit 2
        fi
    done
done
readonly -a resident_ids
if [[ "${BCS_E2E_RESET_RESIDENT_GROUPS:-0}" == 1 ]]; then
    cleanup_driver_groups "$BOT_CEO_UUID"
    cleanup_driver_groups "$BOT_PM_UUID"
fi

# ============================================================================
# Run Tests
# ============================================================================

START_TIME=$(date +%s)

echo ""
info "Running ${#RUN_TESTS[@]} test(s)..."

for entry in "${RUN_TESTS[@]}"; do
    suite="${entry%%:*}"
    test_name="${entry#*:}"
    BCS_CURRENT_SUITE="$suite"
    BCS_CURRENT_TEST="$test_name"
    echo ""
    info "[$suite] $test_name"
    failures_before=$TESTS_FAILED
    e2e_obs_event case_start "$suite" "$test_name" RUNNING ""
    if $test_name; then
        : # test function handles its own assertions
        e2e_obs_event case_end "$suite" "$test_name" PASS "case function exited with 0"
    else
        if [[ "$TESTS_FAILED" -eq "$failures_before" ]]; then
            fail "$test_name exited without recording an assertion failure"
            TESTS_FAILED=$((TESTS_FAILED + 1))
            TESTS_TOTAL=$((TESTS_TOTAL + 1))
            e2e_obs_event case_end "$suite" "$test_name" FAIL "case function exited nonzero without recorded assertion"
        else
            warn "$test_name stopped after a failed assertion"
            e2e_obs_event case_end "$suite" "$test_name" FAIL "case function stopped after a failed assertion"
        fi
    fi
    BCS_CURRENT_SUITE=""
    BCS_CURRENT_TEST=""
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
