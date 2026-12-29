#!/bin/bash
# cli-stories.sh — Complete bcs-cli coverage organized as user journeys.

E2E_TESTS_STORIES+=(story_session_group_page)
story_session_group_page() {
    local rc=0
    get_bcs_cli_bin && python3 "$SCRIPT_DIR/session_group_page_story.py" \
        --cli "$BCS_CLI_BIN_PATH" --binary "${BCS_BIN:-$SCRIPT_DIR/../../target/debug/bcs}" || rc=$?
    assert_eq "Resumed CLI session pages its Groups; replay of a successful webhook delivery is rejected" "$rc" "0"
}

_cli_story_run() {
    local desc="$1" bot="$2"; shift 2
    info "CLI story: bcs-cli $*"
    if bcs_cli_json "$bot" "$@"; then
        pass "$desc"
        TESTS_PASSED=$((TESTS_PASSED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        return 0
    fi
    fail "$desc (exit=$BCS_CLI_EXIT): $(printf '%s' "${BCS_CLI_STDERR:-$BCS_CLI_STDOUT}" | head -c 240)"
    TESTS_FAILED=$((TESTS_FAILED + 1))
    TESTS_TOTAL=$((TESTS_TOTAL + 1))
    return 1
}

_cli_json_array_has_object() {
    local json="$1" path="$2" key="$3" expected="$4" key2="${5:-}" expected2="${6:-}"
    printf '%s' "$json" | python3 -c '
import json, sys
try:
    value = json.load(sys.stdin)
    if sys.argv[1]:
        for part in sys.argv[1].split("."):
            value = value[int(part)] if isinstance(value, list) else value[part]
    found = any(
        isinstance(item, dict)
        and str(item.get(sys.argv[2], "")) == sys.argv[3]
        and (not sys.argv[4] or str(item.get(sys.argv[4], "")) == sys.argv[5])
        for item in value
    )
    print("1" if found else "0")
except Exception:
    print("0")
' "$path" "$key" "$expected" "$key2" "$expected2"
}

_cli_json_has_path() {
    local json="$1" path="$2"
    printf '%s' "$json" | python3 -c '
import json, sys
try:
    value = json.load(sys.stdin)
    for part in sys.argv[1].split("."):
        value = value[int(part)] if isinstance(value, list) else value[part]
    print("1")
except Exception:
    print("0")
' "$path"
}

_cli_json_is_array() {
    printf '%s' "$1" | python3 -c 'import json,sys; print("1" if isinstance(json.load(sys.stdin), list) else "0")' 2>/dev/null || echo 0
}

_cli_story_create_pm_group() {
    local topic="$1" rc=0
    CLI_STORY_GROUP_ID=""
    _bot_mutating=true
    if _cli_story_run "operator creates a CLI-managed group" PM create-group \
        --driver "$BOT_PM_UUID" \
        --participants "$BOT_PM_UUID,$BOT_ENG_UUID" \
        --context "Release coordination through bcs-cli" \
        --topic "$topic"; then
        CLI_STORY_GROUP_ID=$(printf '%s' "$BCS_CLI_STDOUT" | grep -oE 'ID: [A-Za-z0-9_-]+' | head -1 | sed 's/ID: //')
        assert_not_empty "CLI-created group returns an id" "$CLI_STORY_GROUP_ID"
        if [[ -n "$CLI_STORY_GROUP_ID" ]]; then
            group_fixture_track "$CLI_STORY_GROUP_ID" "$BOT_PM_UUID" || rc=1
        else
            rc=1
        fi
    else
        rc=$?
    fi
    _bot_finish_mutation
    return "$rc"
}

_cli_register_and_onboard_fixture() {
    local bot_name="$1" BOT_FIXTURE_TOKEN=""
    bot_fixture_create "$bot_name" || return 1
    local bot_uuid="$BOT_FIXTURE_UUID"

    # Keep the CLI's token and captured output local. Both bcs_cli and
    # _cli_story_run normally print command diagnostics that may echo credentials.
    local BCS_CLI_TOKEN="" BCS_CLI_STDOUT="" BCS_CLI_STDERR="" rc=0
    bcs_cli_json "token:${BOT_FIXTURE_TOKEN}" onboard \
        --name "$bot_name" --summary "Direct CLI onboarding story" \
        --skills "triage,review" --domains "release" --scopes "local" >/dev/null 2>&1 || rc=$?
    assert_eq "operator directly onboards a temporary agent" "$rc" "0"
    [[ "$rc" = 0 ]] || return 1
    _story_fixture_field_eq "direct CLI onboarding keeps the registered bot id" "$BCS_CLI_STDOUT" "bot_uuid" "$bot_uuid"
    _story_fixture_field_eq "direct CLI onboarding is persisted" "$BCS_CLI_STDOUT" "onboarded" "True"
    _story_fixture_field_eq "direct CLI onboarding keeps the selected name" "$BCS_CLI_STDOUT" "name" "$bot_name"

    api_get "/bots/${bot_uuid}"
    _story_fixture_require_ok "directly onboarded CLI agent is queryable" || return 1
    _story_fixture_field_eq "CLI-onboarded capabilities are visible" "$RESPONSE" "capabilities.name" "$bot_name"
}

_story_cli_direct_onboard() {
    _cli_register_and_onboard_fixture "cli-direct-agent-$$-$(date +%s)" || return 1
    local bot_uuid="$BOT_FIXTURE_UUID"
    bot_fixture_delete "$bot_uuid" || return 1
}

# User story: An operator validates and trials a custom workflow before persisting it through bcs-cli.
#
# Flow:
#   Author YAML -> validate against the live BCS runtime -> create a temporary
#   chat group -> query current-session permission -> run once with transient
#   role bindings -> verify the persisted AixUI panel and preserved chat session
#   -> create the persistent state-machine group -> inspect it -> clean up.
#
# Critical assertions:
#   - Validation returns the participant slots and graph summary from BCS.
#   - Current-session authorization is decided by BCS and permits the group owner.
#   - One-shot execution persists an AixUI panel without completing the chat session.
#   - Trial cleanup removes the ephemeral agent but preserves all configured resident identities.
#   - Group creation binds logical roles without embedding Bot UUIDs in YAML.
#   - The created group uses the state-machine strategy and contains both bound bots.
story_cli_operator_creates_custom_collaboration() {
    info "Story: an operator validates, trials, and persists a custom collaboration through bcs-cli"
    # Mixed lifecycle: only the fixture is disposable. The one-shot trial binds
    # resident PM/ENG and retires its own group, not its participants.
    bot_fixture_check_residents || return 1
    _cli_register_and_onboard_fixture "cli-trial-agent-$$-$(date +%s)" || return 1
    local bot_uuid="$BOT_FIXTURE_UUID" rc=0
    _cli_custom_collaboration_flow || rc=1
    bot_fixture_delete "$bot_uuid" || rc=1
    bot_fixture_check_residents || rc=1
    return "$rc"
}

_cli_custom_collaboration_flow() {
    local yaml_file group_id trial_group_id trial_session_id run_id cleanup_status
    yaml_file="$(bcs_cli_mktemp bcs-custom-collaboration.XXXXXX)"
    printf '%s\n' "name: CLI custom release workflow
participants:
  planner:
    display_name: Release planner
    required: true
  reviewer:
    display_name: Engineering reviewer
    required: true
runtime:
  kind: state_machine
  state_machine:
    version: 1
    graph_mode: acyclic
    nodes:
      plan:
        kind: bot_task
        display_name: Plan release
        assignee:
          type: bot_binding
          binding: planner
        instruction: Produce a concise release plan.
        transitions:
          complete:
            targets: [review]
      review:
        kind: bot_task
        display_name: Review release
        assignee:
          type: bot_binding
          binding: reviewer
        instruction: Review the plan and produce the final recommendation.
        final_output: true" > "$yaml_file"

    _cli_story_run "operator validates custom collaboration YAML" "" \
        collaboration validate "$yaml_file" || {
        rm -f "$yaml_file"
        return
    }
    assert_json_eq "custom collaboration YAML is valid" "$BCS_CLI_STDOUT" "valid" "true"
    assert_json_eq "custom collaboration exposes two roles" "$BCS_CLI_STDOUT" "summary.participants" "2"
    assert_json_eq "custom collaboration exposes two nodes" "$BCS_CLI_STDOUT" "summary.nodes" "2"

    _cli_story_create_pm_group "CLI one-shot custom collaboration trial" || {
        rm -f "$yaml_file"
        return
    }
    trial_group_id="$CLI_STORY_GROUP_ID"
    trial_session_id=$(printf '%s\n' "$BCS_CLI_STDOUT" | sed -n 's/^  Session: //p' | head -1)
    assert_not_empty "one-shot trial group returns its current session" "$trial_session_id"
    if [[ -z "$trial_session_id" ]]; then
        api_delete "/groups/${trial_group_id}?bot_id=${BOT_PM_UUID}"
        rm -f "$yaml_file"
        return
    fi

    # Pending-input reads authorize the Human, independently of the Bot token
    # used to start a one-shot Run. Join the operator to the trial session.
    _cli_story_run "operator joins the trial session as a Human" PM \
        session add-member "$trial_session_id" \
        --bot-uuid "human_${BCS_MOCK_USER_ID}" --role consultant || {
        api_delete "/groups/${trial_group_id}?bot_id=${BOT_PM_UUID}"
        rm -f "$yaml_file"
        return
    }

    _cli_story_run "operator checks current-session state-machine permission" PM \
        collaborate permission --session "$trial_session_id" || {
        api_delete "/groups/${trial_group_id}?bot_id=${BOT_PM_UUID}"
        rm -f "$yaml_file"
        return
    }
    assert_json_eq "group owner may run a one-shot state machine" "$BCS_CLI_STDOUT" "allowed" "true"
    assert_json_eq "permission belongs to the current session" "$BCS_CLI_STDOUT" "session_id" "$trial_session_id"
    assert_json_eq "permission belongs to the temporary chat group" "$BCS_CLI_STDOUT" "group_id" "$trial_group_id"

    _cli_story_run "operator trials the custom collaboration in the current session" PM \
        collaborate run "$yaml_file" --session "$trial_session_id" \
        --binding "planner=$BOT_PM_UUID" --binding "reviewer=$BOT_ENG_UUID" \
        --input '{"question":"Review the release workflow before persisting it."}' || {
        api_delete "/groups/${trial_group_id}?bot_id=${BOT_PM_UUID}"
        rm -f "$yaml_file"
        return
    }
    run_id=$(json_path "$BCS_CLI_STDOUT" "run.run_id")
    assert_not_empty "one-shot custom collaboration returns a run id" "$run_id"
    assert_json_eq "one-shot run stays in the current session" "$BCS_CLI_STDOUT" "run.session_id" "$trial_session_id"
    assert_json_eq "one-shot run stays in the temporary chat group" "$BCS_CLI_STDOUT" "run.group_id" "$trial_group_id"
    if [[ -z "$run_id" ]]; then
        api_delete "/groups/${trial_group_id}?bot_id=${BOT_PM_UUID}"
        rm -f "$yaml_file"
        return
    fi

    _cli_story_run "operator queries the exact one-shot execution graph" PM \
        collaborate query --run "$run_id" --graph || return
    assert_json_eq "CLI graph keeps the Run identity" "$BCS_CLI_STDOUT" "run.run_id" "$run_id"
    _cli_story_run "operator checks pending Human input through CLI" PM \
        collaborate query --run "$run_id" --pending || return
    assert_eq "Bot-only workflow exposes no Human response target" "$BCS_CLI_STDOUT" "[]"
    # Exercise the reply guard against a real Bot-only Run; it must never POST
    # a Human response to a node absent from the authorized pending list.
    if bcs_cli_json PM collaborate respond --run "$run_id" --node plan --content "invalid Human reply"; then
        assert_eq "CLI refuses a non-pending Human node" "accepted" "rejected"
    else
        assert_contains "CLI explains that the node is not pending" "$BCS_CLI_STDERR" "not pending"
    fi

    _cli_story_run "operator reloads current-session history after the one-shot run" PM \
        session messages "$trial_session_id" --view-bot "$BOT_PM_UUID" --limit 50 || {
        bot_post "/state-machine-runs/${run_id}/cancel" PM '{"reason":"E2E cleanup"}'
        api_delete "/groups/${trial_group_id}?bot_id=${BOT_PM_UUID}"
        rm -f "$yaml_file"
        return
    }
    assert_contains "one-shot history restores the AixUI state-machine panel" \
        "$BCS_CLI_STDOUT" "bcsPanel.StateMachineRunView"
    assert_contains "restored AixUI panel points at the one-shot run" "$BCS_CLI_STDOUT" "$run_id"

    bot_post "/state-machine-runs/${run_id}/cancel" PM \
        '{"reason":"E2E one-shot trial completed"}'
    require_status "operator cancels the one-shot trial" "200" || return
    cleanup_status=$(json_path "$RESPONSE" "run.status")
    case "$cleanup_status" in
        aborted|completed|failed) cleanup_status="terminal" ;;
    esac
    assert_eq "one-shot trial is terminal after cleanup" "$cleanup_status" "terminal"

    api_get "/sessions/${trial_session_id}"
    require_status "operator reads the chat session after the one-shot trial" "200" || return
    assert_json_eq "one-shot execution preserves the chat session" "$RESPONSE" "status" "running"

    api_delete "/groups/${trial_group_id}?bot_id=${BOT_PM_UUID}"
    require_status "one-shot custom collaboration fixture is cleaned up" "200" || return
    api_get "/groups/${trial_group_id}"
    require_status "one-shot custom collaboration fixture is removed from service" "404" || return

    local _create_rc=0
    _bot_mutating=true
    if _cli_story_run "operator creates the custom collaboration group" PM \
        collaboration create "$yaml_file" --driver "$BOT_PM_UUID" \
        --binding "planner=$BOT_PM_UUID" --binding "reviewer=$BOT_ENG_UUID" \
        --context "Review release readiness through a custom workflow" \
        --topic "CLI custom release workflow"; then
        group_id=$(json_path "$BCS_CLI_STDOUT" "id")
        assert_not_empty "custom collaboration group returns an id" "$group_id"
        if [[ -n "$group_id" ]]; then
            group_fixture_track "$group_id" "$BOT_PM_UUID" || _create_rc=1
        fi
    else
        _create_rc=$?
    fi
    _bot_finish_mutation
    if [[ $_create_rc -ne 0 ]]; then
        rm -f "$yaml_file"
        return "$_create_rc"
    fi
    assert_contains "custom collaboration group contains its driver" "$BCS_CLI_STDOUT" "$BOT_PM_UUID"
    assert_contains "custom collaboration group contains its reviewer" "$BCS_CLI_STDOUT" "$BOT_ENG_UUID"
    rm -f "$yaml_file"
    [[ -n "$group_id" ]] || return

    api_get "/groups/${group_id}"
    require_status "operator reads the custom collaboration group" "200" || return
    assert_json_eq "custom collaboration group uses state-machine strategy" "$RESPONSE" "group_strategy" "state_machine"

    api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
    require_status "custom collaboration fixture is cleaned up" "200" || return
    api_get "/groups/${group_id}"
    require_status "custom collaboration fixture is removed from service" "404" || return
}

# User story: An operator establishes trust and coordinates a release team entirely through bcs-cli.
#
# Flow:
#   Protect an agent -> request and reject friendship -> create and inspect a group
#   -> add a specialist -> list owned groups -> fuse context -> complete one group
#   -> terminate another group -> clean up all fixtures.
#
# Critical assertions:
#   - Rejected friendship never appears in the requester's friend list.
#   - Group identity, driver, and membership survive independent CLI reads.
#   - Context fusion returns a recommendation payload.
#   - Group status and termination are observable as completed states.
story_cli_operator_builds_collaboration_team() {
    info "Story: an operator establishes trust and coordinates a release team through bcs-cli"

    _cli_story_run "customer-service agent protects incoming friendship requests" CS visibility set --value protected || return
    assert_json_eq "protected visibility update succeeds" "$BCS_CLI_STDOUT" "success" "true"
    assert_json_eq "protected visibility is returned" "$BCS_CLI_STDOUT" "data.visibility" "protected"

    _cli_story_run "engineering requests a protected friendship" ENG friend request --bot-uuid "$BOT_CS_UUID" || return
    assert_json_eq "CLI friend request succeeds" "$BCS_CLI_STDOUT" "success" "true"

    _cli_story_run "customer-service lists pending requests" CS friend requests --direction received --status pending || return
    local request_id
    request_id=$(printf '%s' "$BCS_CLI_STDOUT" | python3 -c '
import json,sys
items=json.load(sys.stdin)
for item in items:
    if item.get("from_bot") == sys.argv[1] and item.get("to_bot") == sys.argv[2] and item.get("status") == "pending":
        print(item.get("id", "")); break
' "$BOT_ENG_UUID" "$BOT_CS_UUID" 2>/dev/null)
    assert_not_empty "pending CLI friend request is identifiable" "$request_id"
    [[ -n "$request_id" ]] || return

    _cli_story_run "customer-service rejects the friendship request" CS friend reject --request-id "$request_id" || return
    assert_json_eq "CLI friend rejection succeeds" "$BCS_CLI_STDOUT" "success" "true"

    _cli_story_run "engineering verifies the rejected relationship" ENG friend list || return
    local rejected_absent
    rejected_absent=$(_cli_json_array_has_object "$BCS_CLI_STDOUT" "" "bot_uuid" "$BOT_CS_UUID")
    assert_eq "rejected agent is absent from CLI friend list" "$rejected_absent" "0"

    _cli_story_run "customer-service restores public visibility" CS visibility set --value public || return
    assert_json_eq "public visibility restore succeeds" "$BCS_CLI_STDOUT" "data.visibility" "public"

    _cli_story_create_pm_group "CLI release coordination" || return
    local group_id="$CLI_STORY_GROUP_ID"

    _cli_story_run "operator reads the CLI-managed group" PM get-group --id "$group_id" || return
    assert_json_eq "CLI group read keeps its id" "$BCS_CLI_STDOUT" "id" "$group_id"
    assert_json_eq "CLI group read keeps its driver" "$BCS_CLI_STDOUT" "driver_bot" "$BOT_PM_UUID"

    _cli_story_run "operator adds verification to the group" PM add-member \
        --group "$group_id" --bot-uuid "$BOT_QA_UUID" || return
    _cli_story_run "operator reads the expanded group" PM get-group --id "$group_id" || return
    assert_contains "CLI group read contains the added specialist" "$BCS_CLI_STDOUT" "$BOT_QA_UUID"

    _cli_story_run "operator lists groups containing itself" PM list-groups --batch-size 20 || return
    local cli_group_count api_group_count
    cli_group_count=$(printf '%s' "$BCS_CLI_STDOUT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["returned"])' 2>/dev/null)
    assert_not_empty "CLI current-bot group list exposes its result count" "$cli_group_count"
    assert_contains "CLI current-bot group list contains the managed group" "$BCS_CLI_STDOUT" "$group_id"
    api_get "/bots/${BOT_PM_UUID}/groups?include_session_groups=false&offset=0&limit=20"
    require_status "CLI group list can be checked against the formal bot-group API" "200" || return
    assert_contains "bot-group read-back contains the CLI-managed group" "$RESPONSE" "$group_id"
    api_group_count=$(printf '%s' "$RESPONSE" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(len(d.get("items", [])))' 2>/dev/null)
    assert_eq "CLI current-bot count matches the formal bot-group API" "$cli_group_count" "$api_group_count"

    _cli_story_run "operator fuses team perspectives" PM fuse --group "$group_id" \
        --question "Is the release ready?" \
        --participants "$BOT_PM_UUID,$BOT_ENG_UUID,$BOT_QA_UUID" \
        --focus "release risk" || return
    assert_contains "CLI fusion returns a recommendation" "$BCS_CLI_STDOUT" "recommendation"

    _cli_story_run "operator marks the coordinated group completed" PM group-status \
        --group "$group_id" --status completed --reason "release reviewed" || return
    _cli_story_run "operator verifies the completed group" PM get-group --id "$group_id" || return
    assert_json_eq "CLI group status persists completed" "$BCS_CLI_STDOUT" "status" "completed"

    api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
    require_status "completed CLI group is cleaned up" "200" || return
    api_get "/groups/${group_id}"
    require_status "completed CLI group is removed from service" "404" || return

    _cli_story_create_pm_group "CLI termination drill" || return
    local terminated_group_id="$CLI_STORY_GROUP_ID"
    _cli_story_run "operator terminates a CLI-managed group" PM terminate-group --group "$terminated_group_id" || return
    _cli_story_run "operator reads the terminated group" PM get-group --id "$terminated_group_id" || return
    assert_json_eq "terminated CLI group is completed" "$BCS_CLI_STDOUT" "status" "completed"
    api_delete "/groups/${terminated_group_id}?bot_id=${BOT_PM_UUID}"
    require_status "terminated CLI group is cleaned up" "200" || return
    api_get "/groups/${terminated_group_id}"
    require_status "terminated CLI group is removed from service" "404" || return
}

# User story: A release operator drives a full session and service lifecycle through bcs-cli.
#
# Flow:
#   Create and query a session -> patch it -> add and mute a participant -> chat
#   -> inspect messages -> create an invite -> remove the participant -> complete
#   the session -> invoke, inspect, and wait on a service session -> clean up.
#
# Critical assertions:
#   - Every session mutation is visible through a later CLI read.
#   - Chat history contains the submitted message and invite credentials are usable values.
#   - Completion preserves the exact output payload.
#   - Service status preserves identity and caller isolation; wait has a precise terminal or timeout result.
story_cli_operator_runs_sessions_and_services() {
    info "Story: a release operator runs sessions and services through bcs-cli"
    _cli_story_create_pm_group "CLI session and service lifecycle" || return
    local group_id="$CLI_STORY_GROUP_ID"

    _cli_story_run "operator creates a release session" PM session create \
        --group "$group_id" --title "CLI full session" \
        --input '{"release":"2026.07"}' --meta '{"source":"cli-story"}' || return
    local session_id
    session_id=$(json_path "$BCS_CLI_STDOUT" "session_id")
    assert_not_empty "CLI session creation returns an id" "$session_id"
    assert_json_eq "CLI session belongs to the managed group" "$BCS_CLI_STDOUT" "group_id" "$group_id"
    [[ -n "$session_id" ]] || return

    _cli_story_run "operator lists the created release session" PM session list \
        --group "$group_id" --status running --q "CLI full" \
        --participant "$BOT_PM_UUID" --offset 0 --limit 20 || return
    local listed
    listed=$(_cli_json_array_has_object "$BCS_CLI_STDOUT" "items" "session_id" "$session_id")
    assert_eq "CLI session list contains the created session" "$listed" "1"

    _cli_story_run "operator reads the release session" PM session get "$session_id" || return
    assert_json_eq "CLI session get keeps its id" "$BCS_CLI_STDOUT" "session_id" "$session_id"
    assert_json_eq "CLI session get keeps its title" "$BCS_CLI_STDOUT" "session_title" "CLI full session"

    _cli_story_run "operator renames the release session" PM session patch "$session_id" --title "CLI release sign-off" || return
    assert_json_eq "CLI session patch returns the new title" "$BCS_CLI_STDOUT" "session_title" "CLI release sign-off"

    _cli_story_run "operator adds verification to the session" PM session add-member "$session_id" \
        --bot-uuid "$BOT_QA_UUID" --role consultant || return
    local added
    added=$(_cli_json_array_has_object "$BCS_CLI_STDOUT" "participants" "bot_uuid" "$BOT_QA_UUID")
    assert_eq "CLI session add-member returns verification" "$added" "1"

    _cli_story_run "operator mutes verification in the session" PM session set-member-mode \
        "$session_id" "$BOT_QA_UUID" --mode muted || return
    _cli_story_run "operator reads the updated session membership" PM session get "$session_id" || return
    local muted
    muted=$(_cli_json_array_has_object "$BCS_CLI_STDOUT" "participants" "bot_uuid" "$BOT_QA_UUID" "mode" "muted")
    assert_eq "CLI session read shows verification muted" "$muted" "1"

    local chat_message="CLI release readiness check $$"
    _cli_story_run "operator chats in the release session" PM session chat \
        --session "$session_id" --message "$chat_message" || return
    assert_json_eq "CLI session chat keeps the session id" "$BCS_CLI_STDOUT" "session_id" "$session_id"
    assert_json_eq "CLI session chat keeps the group id" "$BCS_CLI_STDOUT" "group_id" "$group_id"
    assert_eq "CLI session chat exposes delivery results" "$(_cli_json_has_path "$BCS_CLI_STDOUT" "delivery_results")" "1"

    _cli_story_run "operator reads release-session messages" PM session messages "$session_id" \
        --view-bot "$BOT_PM_UUID" --limit 50 || return
    assert_eq "CLI session messages returns a JSON array" "$(_cli_json_is_array "$BCS_CLI_STDOUT")" "1"
    assert_contains "CLI session history contains the submitted message" "$BCS_CLI_STDOUT" "$chat_message"

    _cli_story_run "operator creates a session invite" PM session invite-link "$session_id" --ttl-seconds 300 || return
    assert_json_not_empty "CLI session invite returns a token" "$BCS_CLI_STDOUT" "invite_token"
    assert_json_not_empty "CLI session invite returns a join URL" "$BCS_CLI_STDOUT" "join_url"

    _cli_story_run "operator removes verification from the session" PM session remove-member \
        "$session_id" "$BOT_QA_UUID" || return
    _cli_story_run "operator verifies session membership removal" PM session get "$session_id" || return
    local removed
    removed=$(_cli_json_array_has_object "$BCS_CLI_STDOUT" "participants" "bot_uuid" "$BOT_QA_UUID")
    assert_eq "removed participant is absent from CLI session read" "$removed" "0"

    _cli_story_run "operator completes the release session" PM session complete "$session_id" \
        --output '{"summary":"approved by CLI"}' || return
    assert_json_eq "CLI session completion returns completed" "$BCS_CLI_STDOUT" "status" "completed"
    assert_json_eq "CLI session completion keeps its output" "$BCS_CLI_STDOUT" "output.summary" "approved by CLI"

    _cli_story_run "release pipeline invokes the group service" PM service invoke \
        --group "$group_id" --input '{"commit":"cli123"}' \
        --meta '{"source":"cli-story"}' --caller-id "cli-release-pipeline" \
        --title "CLI automated release audit" --detach || return
    local service_session_id
    service_session_id=$(json_path "$BCS_CLI_STDOUT" "session_id")
    assert_not_empty "CLI service invoke returns a session id" "$service_session_id"
    assert_json_eq "CLI service invoke returns service kind" "$BCS_CLI_STDOUT" "session_kind" "service_invocation"
    [[ -n "$service_session_id" ]] || return

    _cli_story_run "release pipeline checks service status" PM service status "$service_session_id" || return
    assert_json_eq "CLI service status keeps its session id" "$BCS_CLI_STDOUT" "session_id" "$service_session_id"
    assert_json_eq "CLI service status keeps its group" "$BCS_CLI_STDOUT" "group_id" "$group_id"

    info "CLI story: bcs-cli service wait"
    if bcs_cli_json PM service wait "$service_session_id" --timeout-ms 1; then
        pass "CLI service wait returns a completed session"
        TESTS_PASSED=$((TESTS_PASSED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        assert_json_eq "completed CLI service wait keeps its session id" "$BCS_CLI_STDOUT" "session_id" "$service_session_id"
        assert_json_eq "completed CLI service wait is terminal" "$BCS_CLI_STDOUT" "status" "completed"
    else
        if [[ "$BCS_CLI_STDERR" == *"Timed out after"* && "$BCS_CLI_STDERR" == *"$service_session_id"* ]]; then
            pass "CLI service wait returns the precise bounded-timeout contract"
            TESTS_PASSED=$((TESTS_PASSED + 1))
        else
            fail "CLI service wait failed unexpectedly: $(printf '%s' "$BCS_CLI_STDERR" | head -c 240)"
            TESTS_FAILED=$((TESTS_FAILED + 1))
        fi
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
    fi

    api_delete "/sessions/${session_id}?bot_id=${BOT_PM_UUID}"
    require_status "completed CLI chat session is cleaned up" "200" || return
    api_delete "/sessions/${service_session_id}?bot_id=$(urlencode "bot:${BOT_PM_UUID}")"
    require_status "CLI service session is cleaned up" "200" || return
    api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
    require_status "CLI session/service group is cleaned up" "200" || return

    bot_get "/sessions/${session_id}" PM
    require_status "CLI chat session is removed from service" "404" || return
    bot_get "/sessions/${service_session_id}" PM
    require_status "CLI service session is removed from service" "404" || return
    api_get "/groups/${group_id}"
    require_status "CLI session/service group is removed from service" "404" || return
}

# User story: An operator validates channel-management behavior before a provider is installed.
#
# Flow:
#   Attempt to bind a channel -> list bindings -> create an authorized session
#   -> resolve its conversations -> unbind a missing binding -> list again.
#
# Critical assertions:
#   - Bind fails with the explicit disabled-bridge contract and never leaks the supplied secret.
#   - List returns a well-formed items array.
#   - Conversation lookup accepts a participating Bot and returns no mapping
#     when that authorized session has not received a DingTalk message.
#   - Disabled-bridge unbind follows the documented no-op acknowledgement.
#   - No phantom binding appears after the rejected and no-op operations.
story_cli_operator_validates_channel_management() {
    info "Story: an operator validates channel management through bcs-cli"
    local account="cli-channel-$$" missing_id="cli-missing-binding-$$" group_id session_id

    info "CLI story: bcs-cli channel bind"
    if bcs_cli_json CEO channel bind \
        --account "$account" --target-kind bot --target-id "$BOT_CEO_UUID" \
        --visibility full_transcript --env local --robot-code "e2e-robot" \
        --client-id "e2e-client" --client-secret "not-a-real-secret" \
        --send-mode normal --message-type markdown; then
        fail "CLI channel bind unexpectedly succeeded without a channel provider"
        TESTS_FAILED=$((TESTS_FAILED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        return
    fi
    # Accept both the fully-disabled bridge and the enabled-bridge-missing-provider
    # contract: both are designed rejections with the same secret-redaction guarantee.
    if [[ ( "$BCS_CLI_STDERR" == *"channel bridge is disabled"* || "$BCS_CLI_STDERR" == *"channel provider"*"is not available"* ) && "$BCS_CLI_STDERR" != *"not-a-real-secret"* ]]; then
        pass "CLI channel bind returns the redacted disabled-bridge or missing-provider contract"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "CLI channel bind error is unexpected or leaked its secret: $(printf '%s' "$BCS_CLI_STDERR" | head -c 240)"
        TESTS_FAILED=$((TESTS_FAILED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    _cli_story_run "operator lists channel bindings" CEO channel list || return
    assert_eq "CLI channel list exposes items" "$(_cli_json_has_path "$BCS_CLI_STDOUT" "items")" "1"

    _cli_story_create_pm_group "CLI channel conversation lookup" || return
    group_id="$CLI_STORY_GROUP_ID"
    _cli_story_run "operator creates an authorized channel lookup session" PM session create \
        --group "$group_id" --title "CLI channel lookup" || return
    session_id=$(json_path "$BCS_CLI_STDOUT" "session_id")
    assert_not_empty "CLI channel lookup fixture returns a session id" "$session_id"
    [[ -n "$session_id" ]] || return

    _cli_story_run "participating bot resolves DingTalk conversations for a session" PM channel conversation-id \
        --session "$session_id" || return
    assert_json_eq "CLI channel conversation lookup remains empty" "$BCS_CLI_STDOUT" "items" "[]"

    _cli_story_run "operator unbinds a missing disabled-bridge binding" CEO channel unbind --id "$missing_id" || return
    assert_json_eq "CLI channel unbind acknowledges the no-op" "$BCS_CLI_STDOUT" "ok" "true"

    _cli_story_run "operator confirms no phantom channel binding exists" CEO channel list || return
    assert_json_eq "CLI channel list remains empty" "$BCS_CLI_STDOUT" "items" "[]"

    api_delete "/sessions/${session_id}?bot_id=${BOT_PM_UUID}"
    require_status "CLI channel lookup session is cleaned up" "200" || return
    api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
    require_status "CLI channel lookup group is cleaned up" "200" || return

    bot_get "/sessions/${session_id}" PM
    require_status "CLI channel lookup session is removed from service" "404" || return
    api_get "/groups/${group_id}"
    require_status "CLI channel lookup group is removed from service" "404" || return
}

_cli_story_exercise_context_presets() {
    local group_id="$1" session_id="$2"
    local query="groupId=$(urlencode "$group_id")"
    local session_query="$query&sessionId=$(urlencode "$session_id")"

    api_post "/groupcontext/manage/list-preset?$query" '{}'
    require_status "driver Bot owner lists presets for management" "200" || return
    assert_json_eq "Human management response exposes edit capability" "$RESPONSE" "can_manage" "true"
    bot_post "/groupcontext/manage/list-preset?$query" PM '{}'
    require_status "Bot cannot list presets through the Human management API" "403" || return
    bot_post "/groupcontext/manage/add-preset?$query" PM '{"name":"Timeline"}'
    require_status "Bot credentials cannot manage preset definitions" "403" || return
    api_post "/groupcontext/manage/add-preset?$query" '{"name":"Timeline","description":"Incident timeline"}'
    require_status "driver Bot owner defines a context preset" "200" || return
    api_post "/groupcontext/manage/add-preset?$query" '{"name":"Timeline"}'
    require_status "duplicate preset name is rejected" "409" || return
    assert_contains "duplicate preset error asks the owner to rename" "$RESPONSE" "请重命名后重试"
    bot_post "/groupcontext/list-preset?$query" PM '{}'
    require_status "Bot can discover preset definitions through the runtime API" "200" || return
    assert_eq "runtime response omits Human edit capability" "$(_cli_json_has_path "$RESPONSE" can_manage)" "0"

    _cli_story_run "group member discovers the preset through CLI" PM group-context list-preset \
        --group-id "$group_id" || return
    assert_eq "preset discovery includes its description" \
        "$(_cli_json_array_has_object "$BCS_CLI_STDOUT" presets name Timeline description "Incident timeline")" "1"

    bot_post "/groupcontext/list-preset?$query" CEO '{}'
    require_status "Bot outside the group cannot discover its presets" "403" || return
    assert_contains "discovery denial prompts for a Session ID" "$RESPONSE" "--session-id"
    bot_post "/groupcontext/list-preset?$session_query" CEO '{}'
    require_status "Session ID alone does not authorize a nonmember" "403" || return

    _cli_story_run "driver adds the guest only to the Session" PM session add-member "$session_id" \
        --bot-uuid "$BOT_CEO_UUID" --role consultant || return
    _cli_story_run "Session-only guest discovers presets using its Session ID" CEO group-context list-preset \
        --group-id "$group_id" --session-id "$session_id" || return
    assert_eq "Session guest discovers the same preset" \
        "$(_cli_json_array_has_object "$BCS_CLI_STDOUT" presets name Timeline)" "1"

    bot_post "/groupcontext/add?$session_query" PM \
        '{"name":"timeline","scope_level":"session","content":"Wrong spelling","visible_to":{"userIds":[]},"preset":true}'
    require_status "preset selection is case-sensitive" "400" || return
    bot_post "/groupcontext/add?$session_query" PM \
        '{"name":"Timeline","scope_level":"session","content":"Missing preset flag","visible_to":{"userIds":[]}}'
    require_status "reserved preset name requires explicit selection" "400" || return

    _cli_story_run "Session guest adds context using the preset" CEO group-context add \
        --group-id "$group_id" --session-id "$session_id" --scope-level session \
        --name Timeline --content "Incident began at 09:00" --preset || return
    assert_json_eq "preset context add succeeds" "$BCS_CLI_STDOUT" "status" "ok"

    api_post "/groupcontext/manage/update-preset?$query" '{"name":"Timeline","new_name":"IncidentTimeline","description":"Updated timeline"}'
    require_status "driver Bot owner renames the preset" "200" || return
    _cli_story_run "group member discovers the renamed preset" PM group-context list-preset \
        --group-id "$group_id" || return
    assert_eq "discovery returns the updated preset name and description" \
        "$(_cli_json_array_has_object "$BCS_CLI_STDOUT" presets name IncidentTimeline description "Updated timeline")" "1"

    api_post "/groupcontext/manage/delete-preset?$query" '{"name":"IncidentTimeline"}'
    require_status "driver Bot owner deletes the preset definition" "200" || return
    api_post "/groupcontext/manage/delete-preset?$query" '{"name":"IncidentTimeline"}'
    require_status "deleting an unknown preset reports not found" "404" || return
    _cli_story_run "Session guest reads the existing context after preset deletion" CEO group-context get \
        --session-id "$session_id" --scope-level session --name Timeline || return
    assert_eq "deleting a preset preserves context content and original name" \
        "$(_cli_json_array_has_object "$BCS_CLI_STDOUT" items name Timeline content "Incident began at 09:00")" "1"
}

# A Human compares the collaboration session view with the group management view.
_cli_story_exercise_shared_info() {
    local group_id="$1" session_id="$2" name="$3" round_id="$4" updated="$5"
    local query="groupId=$(urlencode "$group_id")"
    local session_query="$query&sessionId=$(urlencode "$session_id")"

    api_post "/groupcontext/shared-info?$session_query" '{}'
    require_status "Human reads the shared info of a Session through managed Bots" "200" || return
    assert_eq "Human sees the latest Group context" \
        "$(_cli_json_array_has_object "$RESPONSE" items scope_level group content "$updated")" "1"
    assert_eq "Human sees the Session context" \
        "$(_cli_json_array_has_object "$RESPONSE" items scope_level session scope "$session_id")" "1"
    assert_eq "Human sees the Round context" \
        "$(_cli_json_array_has_object "$RESPONSE" items scope_level round scope "$round_id")" "1"

    api_post "/groupcontext/shared-info?$session_query&view_bot_id=$(urlencode "$BOT_PM_UUID")" '{}'
    require_status "Human opens shared info as the managed Session Bot" "200" || return
    assert_eq "Bot view exposes the context readable by that Bot" \
        "$(_cli_json_array_has_object "$RESPONSE" items name "$name" scope_level group)" "1"

    bot_post "/groupcontext/shared-info?$session_query" CEO '{}'
    require_status "Session-only Bot can open shared info" "200" || return
    assert_eq "Session-only Bot cannot read a Group entry restricted to the driver" \
        "$(_cli_json_array_has_object "$RESPONSE" items name "$name" scope_level group)" "0"
    assert_eq "Session-only Bot can read the public Session entry" \
        "$(_cli_json_array_has_object "$RESPONSE" items name Timeline scope_level session)" "1"

    api_post "/groupcontext/shared-info?$query" '{}'
    require_status "Human opens group management shared info" "200" || return
    assert_json_eq "Group-only Human view excludes entries restricted to a managed Bot" "$RESPONSE" "items" "[]"
}

# Exercise the browser-facing contract against the same Group and Session.
_cli_story_exercise_context_openapi() {
    local group_id="$1" session_id="$2" round_id="$3" updated="$4"
    local prefix="/openapi/v1/collaboration/groupcontext"
    local query="groupId=$(urlencode "$group_id")"
    local session_query="$query&sessionId=$(urlencode "$session_id")"
    local signing_key="${AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE:-avernet-dev-signing-key-NOT-FOR-PROD}"
    local principal
    principal=$(python3 "${SCRIPT_DIR}/group_session_ws_probe.py" principal \
        --user-id "$BCS_MOCK_USER_ID" --username "$BCS_MOCK_USER_NICK_NAME" \
        --tenant bcs-e2e --signing-key "$signing_key")
    assert_not_empty "Group Context OpenAPI fixture has a Gateway Principal" "$principal"
    [[ -n "$principal" ]] || return 1
    local principal_header="X-Avernet-Principal: $principal"

    api_request_headers POST "$prefix/shared-info?$session_query&view_bot_id=$(urlencode "$BOT_PM_UUID")" '{}' "$principal_header"
    require_status "Human reads OpenAPI shared info as the driver Bot" "200" || return
    assert_eq "OpenAPI shared info includes the latest Group context" \
        "$(_cli_json_array_has_object "$RESPONSE" data.items scope_level group content "$updated")" "1"
    assert_eq "OpenAPI shared info includes the Session context" \
        "$(_cli_json_array_has_object "$RESPONSE" data.items scope_level session scope "$session_id")" "1"
    assert_eq "OpenAPI shared info includes the Round context" \
        "$(_cli_json_array_has_object "$RESPONSE" data.items scope_level round scope "$round_id")" "1"

    api_request_headers POST "$prefix/manage/add-preset?$query" '{"name":"BrowserTimeline","description":"Browser timeline"}' "$principal_header"
    require_status "Human adds a preset through OpenAPI" "200" || return
    api_request_headers POST "$prefix/manage/add-preset?$query" '{"name":"BrowserTimeline"}' "$principal_header"
    require_status "OpenAPI rejects a duplicate preset" "409" || return

    api_request_headers POST "$prefix/list-preset?$session_query" '{}' "$principal_header"
    require_status "Human lists presets through OpenAPI" "200" || return
    assert_eq "OpenAPI preset list includes the created preset" \
        "$(_cli_json_array_has_object "$RESPONSE" data.presets name BrowserTimeline description "Browser timeline")" "1"

    api_request_headers POST "$prefix/manage/update-preset?$query" \
        '{"name":"BrowserTimeline","new_name":"BrowserPlan","description":"Updated browser timeline"}' "$principal_header"
    require_status "Human updates a preset through OpenAPI" "200" || return
    api_request_headers POST "$prefix/manage/list-preset?$query" '{}' "$principal_header"
    require_status "Human lists managed presets through OpenAPI" "200" || return
    assert_json_eq "OpenAPI management list confirms the Human can manage presets" "$RESPONSE" data.can_manage true
    assert_eq "OpenAPI management list includes the renamed preset" \
        "$(_cli_json_array_has_object "$RESPONSE" data.presets name BrowserPlan description "Updated browser timeline")" "1"

    api_request_headers POST "$prefix/manage/delete-preset?$query" '{"name":"BrowserPlan"}' "$principal_header"
    require_status "Human deletes a preset through OpenAPI" "200" || return
    api_request_headers POST "$prefix/manage/list-preset?$query" '{}' "$principal_header"
    require_status "Human lists managed presets after deletion" "200" || return
    assert_json_eq "OpenAPI management list no longer returns the deleted preset" "$RESPONSE" data.presets '[]'
}

# User story: The driver Bot owner manages Preset definitions, and Bots
# discover and use them from Group and Session membership.
# The same workspace exercises ordinary Group Context at each scope.
story_cli_operator_manages_group_context() {
    info "Story: an operator manages Group Context through bcs-cli"
    local group_id session_id round_id ctx_name content updated session_content round_content list_has_item get_has_content get_has_updated

    _cli_story_create_pm_group "CLI group-context workspace" || return
    group_id="$CLI_STORY_GROUP_ID"
    session_id=$(printf '%s\n' "$BCS_CLI_STDOUT" | sed -n 's/^  Session: //p' | head -1)
    assert_not_empty "CLI group-context workspace returns a session id" "$session_id"
    if [[ -z "$session_id" ]]; then
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    fi
    ctx_name="cli_e2e_context_$$"
    content="initial group context from cli e2e"
    updated="updated group context from cli e2e"
    session_content="session group context from cli e2e"
    round_content="round group context from cli e2e"
    round_id="${session_id}:round-cli-e2e-$$"

    _cli_story_run "operator adds a group context entry" PM group-context add \
        --group-id "$group_id" \
        --name "$ctx_name" \
        --scope-level group \
        --content "$content" \
        --visible-to "{\"userIds\":[\"$BOT_PM_UUID\"]}" \
        --collect-from "{\"userIds\":[\"$BOT_PM_UUID\"]}" || {
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    }
    assert_json_eq "CLI group-context add succeeds" "$BCS_CLI_STDOUT" "status" "ok"

    _cli_story_run "operator adds a session context entry" PM group-context add \
        --group-id "$group_id" \
        --session-id "$session_id" \
        --name "$ctx_name" \
        --scope-level session \
        --content "$session_content" \
        --visible-to "{\"userIds\":[\"$BOT_PM_UUID\"]}" \
        --collect-from "{\"userIds\":[\"$BOT_PM_UUID\"]}" || {
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    }
    assert_json_eq "CLI group-context session add succeeds" "$BCS_CLI_STDOUT" "status" "ok"

    _cli_story_run "operator adds a round context entry" PM group-context add \
        --group-id "$group_id" \
        --session-id "$session_id" \
        --round-id "$round_id" \
        --name "$ctx_name" \
        --scope-level round \
        --content "$round_content" \
        --visible-to "{\"userIds\":[\"$BOT_PM_UUID\"]}" \
        --collect-from "{\"userIds\":[\"$BOT_PM_UUID\"]}" || {
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    }
    assert_json_eq "CLI group-context round add succeeds" "$BCS_CLI_STDOUT" "status" "ok"

    _cli_story_run "operator gets the group context entry" PM group-context get \
        --group-id "$group_id" \
        --name "$ctx_name" \
        --scope-level group \
        --limit 3 || {
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    }
    get_has_content=$(_cli_json_array_has_object "$BCS_CLI_STDOUT" "items" "name" "$ctx_name" "content" "$content")
    assert_eq "CLI group-context get returns the added content" "$get_has_content" "1"

    _cli_story_run "operator updates the group context entry" PM group-context update \
        --group-id "$group_id" \
        --name "$ctx_name" \
        --scope-level group \
        --content "$updated" \
        --visible-to "{\"userIds\":[\"$BOT_PM_UUID\"]}" \
        --change-reason "e2e update" || {
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    }
    assert_json_eq "CLI group-context update succeeds" "$BCS_CLI_STDOUT" "status" "ok"

    _cli_story_run "operator lists group context entries" PM group-context list \
        --group-id "$group_id" \
        --session-id "$session_id" \
        --round-id "$round_id" \
        --scope-levels group,session,round || {
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    }
    list_has_item=$(_cli_json_array_has_object "$BCS_CLI_STDOUT" "contexts" "name" "$ctx_name" "permission" "WRO")
    assert_eq "CLI group-context list returns the updated metadata" "$list_has_item" "1"

    _cli_story_run "operator gets the updated group context entry" PM group-context get \
        --group-id "$group_id" \
        --name "$ctx_name" \
        --scope-level group || {
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    }
    get_has_updated=$(_cli_json_array_has_object "$BCS_CLI_STDOUT" "items" "name" "$ctx_name" "content" "$updated")
    assert_eq "CLI group-context get returns the updated content" "$get_has_updated" "1"

    _cli_story_exercise_context_presets "$group_id" "$session_id" || {
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    }

    _cli_story_exercise_shared_info "$group_id" "$session_id" "$ctx_name" "$round_id" "$updated" || {
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    }

    _cli_story_exercise_context_openapi "$group_id" "$session_id" "$round_id" "$updated" || {
        api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
        return
    }

    api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
    require_status "CLI group-context group is cleaned up" "200" || return
    api_get "/groups/${group_id}"
    require_status "CLI group-context group is removed from service" "404" || return
}
