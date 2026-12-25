#!/bin/bash
# cli.sh — bcs-cli e2e tests (CLI client wrapper path).
# Covers bcs-cli top-level commands that are not group/friend operations
# (those live in group.sh / friends.sh to reuse their fixtures).

# Consumed by e2e.sh
E2E_TESTS_CLI=(
    "test_cli_health"
    "test_cli_list"
    "test_cli_get"
    "test_cli_discover"
    "test_cli_visibility_get_set"
    "test_cli_connect"
    "test_cli_onboard"
    "test_cli_update_status"
    "test_cli_chat"
    "test_cli_list_groups"
    "test_cli_friend"
)

# bcs-cli's visibility/friend commands resolve the "current bot" from
# $BOT_DATA_DIR/.bcs/session.json (NOT from --token). bcs_cli (in common.sh)
# sets BOT_DATA_DIR inline per call so no global leak occurs.

# health: no auth.
test_cli_health() {
    info "CLI: bcs-cli health (no auth)"
    bcs_cli "" health || { fail "bcs-cli health exited $BCS_CLI_EXIT"; TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    if _cli_contains "$BCS_CLI_STDOUT" "status" || _cli_contains "$BCS_CLI_STDOUT" "ok" || _cli_contains "$BCS_CLI_STDOUT" "healthy"; then
        pass "bcs-cli health returned a health payload"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "bcs-cli health payload unexpected: $(printf '%s\n' "$BCS_CLI_STDOUT" | head -c 120)"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
}

test_cli_list() {
    info "CLI: bcs-cli list"
    ensure_cli_token CEO || { skip_case "no token"; TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    bcs_cli CEO list || { fail "bcs-cli list exited $BCS_CLI_EXIT"; TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    # Structural check: list must produce a well-formed roster page.
    _cli_contains "$BCS_CLI_STDOUT" "Bots in network" || { fail "bcs-cli list is not a well-formed roster page"; TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    local BCS_CLI_STDOUT_SAVED="$BCS_CLI_STDOUT"
    # Per-fixture filtered presence via discover --query (no first-page dependence).
    # Skip the caller (CEO): discover excludes the caller's own bot by design.
    local hit=0
    local total=5
    local u
    for u in "$BOT_PM_UUID" "$BOT_ENG_UUID" "$BOT_QA_UUID" "$BOT_CS_UUID"; do
        # bcs_cli stores output in BCS_CLI_STDOUT in the current shell; run it
        # directly instead of in a command substitution, which would discard that
        # assignment in a subshell.
        if ! bcs_cli CEO discover --query "$u"; then
            fail "bcs-cli discover for fixture $u exited $BCS_CLI_EXIT"
            TESTS_FAILED=$((TESTS_FAILED+1))
            TESTS_TOTAL=$((TESTS_TOTAL+1))
            return 1
        fi
        if _cli_contains "$BCS_CLI_STDOUT" "$u"; then hit=$((hit+1)); fi
    done
    # Also confirm the caller (CEO) exists via the list we already fetched.
    if _cli_contains "$BCS_CLI_STDOUT_SAVED" "$BOT_CEO_UUID"; then
        hit=$((hit+1))
    fi
    if [[ "$hit" -eq "$total" ]]; then
        pass "bcs-cli list structure OK + discover found $((total-1)) non-caller fixtures + CEO in list"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "bcs-cli list matched $hit/$total fixtures via discover/list"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
}

test_cli_get() {
    info "CLI: bcs-cli get <uuid>"
    ensure_cli_token CEO || { skip_case "no token"; TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    bcs_cli CEO get "$BOT_CEO_UUID" || { fail "bcs-cli get exited $BCS_CLI_EXIT"; TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    if _cli_contains "$BCS_CLI_STDOUT" "$BOT_CEO_UUID"; then
        pass "bcs-cli get returned the requested bot"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "bcs-cli get did not echo the target UUID"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
}

test_cli_discover() {
    info "CLI: bcs-cli discover"
    ensure_cli_token CEO || { skip_case "no token"; TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    # Use the same fixture name as resolve_all_bot_uuids; deployments may rename CS.
    bcs_cli CEO discover --query "$BOT_CS_ID" || { fail "bcs-cli discover exited $BCS_CLI_EXIT"; TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    if _cli_contains "$BCS_CLI_STDOUT" "$BOT_CS_UUID"; then
        pass "bcs-cli discover matched the CS bot by name ($BOT_CS_ID)"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "bcs-cli discover did not return the expected CS bot for query '$BOT_CS_ID'"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
}

# visibility get + set + restore: side effect, but cheap and self-contained.
test_cli_visibility_get_set() {
    info "CLI: bcs-cli visibility get/set"
    ensure_cli_token CEO || { skip_case "no token"; TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    bcs_cli CEO visibility get || { fail "visibility get exited $BCS_CLI_EXIT"; TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    local before
    before="$(_cli_json_field "$BCS_CLI_STDOUT" visibility 2>/dev/null)"
    # Default CLI output is the stable human-readable contract
    # `Visibility: <value>`; --json uses the field parsed above.
    [[ -z "$before" ]] && before="$(printf '%s\n' "$BCS_CLI_STDOUT" | sed -nE 's/^Visibility: (public|protected|private)$/\1/p' | head -1)"
    # Set to public, verify, restore.
    if ! bcs_cli CEO visibility set --value public; then
        fail "visibility set public exited $BCS_CLI_EXIT"
        TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return
    fi
    bcs_cli CEO visibility get || true
    if _cli_contains "$BCS_CLI_STDOUT" "public"; then
        pass "bcs-cli visibility set public took effect"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "visibility get after set did not show public"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
    if [[ -z "$before" ]]; then
        fail "visibility get did not expose the original value"
        TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return
    fi
    if ! bcs_cli CEO visibility set --value "$before"; then
        fail "visibility restore to $before exited $BCS_CLI_EXIT"
        TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return
    fi
    bcs_cli CEO visibility get || true
    if _cli_contains "$BCS_CLI_STDOUT" "$before"; then
        pass "bcs-cli visibility restored to $before"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "visibility get after restore did not show $before"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
}

# connect: re-connect with CEO's existing token; expect a session/token back.
# NOTE: bcs_cli already injects --token after the subcommand, so do NOT pass
# --token here (a second --token is a clap duplicate-arg error). connect is one
# of the few commands that outputs JSON ({"is_new":...,"token":...}).
test_cli_connect() {
    info "CLI: bcs-cli connect"
    ensure_cli_token CEO || { skip_case "no token"; TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    if ! bcs_cli CEO connect; then
        fail "bcs-cli connect exited $BCS_CLI_EXIT"
        TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return
    fi
    if _cli_contains "$BCS_CLI_STDOUT" "$BCS_CLI_TOKEN" || _cli_contains "$BCS_CLI_STDOUT" "token"; then
        pass "bcs-cli connect returned a session/token"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "bcs-cli connect did not return a token"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
}

# onboard: exercise the onboard command WITHOUT mutating an existing bot.
# Calling the onboard API with CEO's token would re-register/RENAME CEO
# (capabilities.name), which breaks resolve_bot_uuid "CEO" for the whole suite.
# Use --web, which prints a registration URL and does NOT call the API.
test_cli_onboard() {
    info "CLI: bcs-cli onboard --web (non-mutating)"
    ensure_cli_token CEO || { skip_case "no token"; TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    local name="cli_e2e_bot_probe"
    if ! bcs_cli CEO onboard --web --name "$name" --summary "e2e throwaway"; then
        fail "bcs-cli onboard --web exited $BCS_CLI_EXIT"
        TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return
    fi
    # --web prints a registration URL containing the bot name; assert it.
    if _cli_contains "$BCS_CLI_STDOUT" "register" && _cli_contains "$BCS_CLI_STDOUT" "$name"; then
        pass "bcs-cli onboard --web produced a registration URL"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "bcs-cli onboard --web output unexpected: $(printf '%s\n' "$BCS_CLI_STDOUT" | head -c 120)"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
}

# update-status: set CEO idle, then restore busy. `get` output has no Status
# field, so we assert on update-status's own success output (exit 0 + "Status").
test_cli_update_status() {
    info "CLI: bcs-cli update-status"
    ensure_cli_token CEO || { skip_case "no token"; TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    if ! bcs_cli CEO update-status --status idle; then
        fail "update-status idle exited $BCS_CLI_EXIT"
        TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return
    fi
    if _cli_contains "$BCS_CLI_STDOUT" "Status"; then
        pass "bcs-cli update-status idle accepted (CLI path ok)"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "bcs-cli update-status output unexpected: $(printf '%s\n' "$BCS_CLI_STDOUT" | head -c 120)"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
    # Restore to busy (demo default-ish).
    bcs_cli CEO update-status --status busy >/dev/null 2>&1 || true
}

# chat: 1:1 message via CLI, detached so e2e does not block on bot response.
test_cli_chat() {
    info "CLI: bcs-cli chat (detach)"
    ensure_cli_token CEO || { skip_case "no token"; TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    if ! bcs_cli CEO chat --bot-uuid "$BOT_PM_UUID" --message "hello from cli e2e" --detach; then
        # --detach may not exist on this bcs-cli version; retry blocking.
        warn "chat --detach failed ($BCS_CLI_EXIT); retrying without --detach"
        if ! bcs_cli CEO chat --bot-uuid "$BOT_PM_UUID" --message "hello from cli e2e"; then
            fail "bcs-cli chat exited $BCS_CLI_EXIT"
            TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return
        fi
    fi
    # chat --detach prints a run/session handle. The default (no --json) now
    # returns a single JSON object with lowercase "run_id"/"session_id" keys;
    # --no-json still prints the human "Run:"/"Session:" lines. Accept either.
    if _cli_contains "$BCS_CLI_STDOUT" "Run:" || _cli_contains "$BCS_CLI_STDOUT" "Session:" || _cli_contains "$BCS_CLI_STDOUT" '"run_id"' || _cli_contains "$BCS_CLI_STDOUT" '"session_id"'; then
        pass "bcs-cli chat returned a run/session handle"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "bcs-cli chat output had no run/session handle: $(printf '%s\n' "$BCS_CLI_STDOUT" | head -c 120)"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
    local run_id
    run_id=$(printf '%s' "$BCS_CLI_STDOUT" | jq -r '.run_id // empty')
    if [[ -n "$run_id" ]]; then
        if bcs_cli CEO chat-run status --run-id "$run_id"; then
            pass "bcs-cli chat-run status returns the admitted run"
            TESTS_PASSED=$((TESTS_PASSED+1))
        else
            fail "bcs-cli chat-run status failed"
            TESTS_FAILED=$((TESTS_FAILED+1))
        fi
        TESTS_TOTAL=$((TESTS_TOTAL+1))
        if bcs_cli CEO chat-run cancel --run-id "$run_id"; then
            pass "bcs-cli chat-run cancel returns the authoritative cancellation state"
            TESTS_PASSED=$((TESTS_PASSED+1))
        else
            fail "bcs-cli chat-run cancel failed"
            TESTS_FAILED=$((TESTS_FAILED+1))
        fi
        TESTS_TOTAL=$((TESTS_TOTAL+1))
    fi

}

# list-groups: list groups where the current session bot is a formal member.
test_cli_list_groups() {
    info "CLI: bcs-cli list-groups"
    ensure_cli_token CEO || { skip_case "no token"; TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    if ! bcs_cli CEO list-groups; then
        fail "bcs-cli list-groups exited $BCS_CLI_EXIT"
        TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return
    fi
    local valid_shape
    valid_shape=$(printf '%s\n' "$BCS_CLI_STDOUT" | python3 -c '
import json, sys
try:
    payload = json.load(sys.stdin)
    items = payload["items"]
    returned = payload["returned"]
    total = payload["total"]
    has_more = payload["has_more"]
    ok = (
        isinstance(items, list)
        and returned == len(items)
        and isinstance(total, int)
        and total >= returned
        and isinstance(has_more, bool)
        and all(isinstance(item, dict) and (item.get("group_id") or item.get("id")) for item in items)
    )
except Exception:
    ok = False
print("1" if ok else "0")
' 2>/dev/null)
    if [[ "$valid_shape" = "1" ]]; then
        pass "bcs-cli list-groups returned a valid group-list shape"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "bcs-cli list-groups unexpected output: $(printf '%s\n' "$BCS_CLI_STDOUT" | head -c 120)"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
}

# friend list: list friends of the current bot.
test_cli_friend() {
    info "CLI: bcs-cli friend list"
    ensure_cli_token CEO || { skip_case "no token"; TESTS_TOTAL=$((TESTS_TOTAL+1)); return; }
    # First ensure CEO is friends with 研发 from prior friends.sh setup (idempotent).
    if ! bcs_cli CEO friend list; then
        fail "bcs-cli friend list exited $BCS_CLI_EXIT"
        TESTS_FAILED=$((TESTS_FAILED+1)); TESTS_TOTAL=$((TESTS_TOTAL+1)); return
    fi
    # Assert that 研发的 UUID appears in the list (friends.sh request+accept test pairs them).
    if _cli_contains "$BCS_CLI_STDOUT" "$BOT_ENG_UUID"; then
        pass "bcs-cli friend list contains 研发"
        TESTS_PASSED=$((TESTS_PASSED+1))
    else
        fail "bcs-cli friend list did not contain the expected 研发 bot"
        TESTS_FAILED=$((TESTS_FAILED+1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL+1))
}
