#!/bin/bash
# stories.sh — User-story-oriented BCS Adapter API E2E suite.
#
# The public test list intentionally exposes stories, not one case per route.
# Each story follows a real user/operator journey and validates both response
# contracts and observable state transitions. The step functions from the
# older domain files remain reusable implementation details; they are not
# registered as standalone default cases.

E2E_TESTS_STORIES=(
    "story_human_manages_delivery_policy"
    "story_user_prepares_agent_network"
    "story_user_builds_trusted_team"
    "story_user_operates_group_workspace"
    "story_user_runs_and_shares_sessions"
    "story_user_has_direct_agent_conversation"
    "story_user_runs_structured_collaboration"
    "story_provider_operator_publishes_agent"
    "story_user_validates_external_channel_setup"
    "story_operator_coordinates_with_cli"
    "story_cli_operator_creates_custom_collaboration"
    "story_cli_operator_builds_collaboration_team"
    "story_cli_operator_runs_sessions_and_services"
    "story_cli_operator_validates_channel_management"
    "story_cli_operator_manages_group_context"
    "story_session_file_workspace"
)
if [[ -n "$(mock_view_base_url)" ]]; then
    E2E_TESTS_STORIES+=("story_user_receives_group_event_webhooks")
    E2E_TESTS_STORIES+=("story_provider_callback_survives_slow_judge")
fi

require_status() {
    local desc="$1" expected="$2"
    assert_status "$desc" "$expected"
    if [[ "$HTTP_STATUS" != "$expected" ]]; then
        warn "response: $(printf '%s' "$RESPONSE" | head -c 300)"
    fi
    [[ "$HTTP_STATUS" = "$expected" ]]
}

# Human operators can read and replace the queue policy with optimistic locking.
# Preserve flow switches and Bot modes: this story must not enable queues for
# the other stories. Restore the original policy (not its historical version).
story_human_manages_delivery_policy() {
    info "Story: human manages queue policy; Bot credentials cannot administer it"
    local path="/admin/message-delivery/policy"
    local original version next_version updated body restore_body
    api_get "$path"
    require_status "human reads delivery policy" "200" || return
    original=$(printf '%s' "$RESPONSE" | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)["policy"], sort_keys=True, separators=(",", ":")))') || return
    version=$(json_path "$RESPONSE" "version")
    [[ "$version" =~ ^[0-9]+$ ]] || { assert_eq "policy version is an integer" "$version" "integer"; return 1; }
    next_version=$((version + 1))
    updated=$(printf '%s' "$original" | python3 -c 'import json,sys; p=json.load(sys.stdin); p["max_context_messages"]=23 if p["max_context_messages"] != 23 else 24; print(json.dumps(p, sort_keys=True, separators=(",", ":")))') || return
    body="{\"expected_version\":${version},\"policy\":${updated}}"
    restore_body="{\"expected_version\":${next_version},\"policy\":${original}}"

    bot_get "$path" CEO
    assert_status "Bot cannot read administrative delivery policy" "403"
    bot_put "$path" CEO "$body"
    assert_status "Bot cannot replace administrative delivery policy" "403"
    api_get "$path"
    require_status "human reads policy after denied Bot writes" "200" || return
    assert_json_eq "denied write preserves version" "$RESPONSE" "version" "$version"
    assert_json_eq "denied write preserves policy" "$RESPONSE" "policy" "$original"

    # Do not return early after attempting a write: always attempt the CAS
    # restoration, including when a write response is lost or malformed.
    api_put "$path" "$body"
    assert_status "human replaces policy with matching version" "200"
    assert_json_eq "successful update increments version" "$RESPONSE" "version" "$next_version"
    assert_json_eq "update records the human operator" "$RESPONSE" "updated_by" "human_${BCS_MOCK_USER_ID}"
    assert_json_eq "update returns complete policy" "$RESPONSE" "policy" "$updated"
    api_get "$path"
    assert_status "human reads back updated policy" "200"
    assert_json_eq "readback exposes new version" "$RESPONSE" "version" "$next_version"
    assert_json_eq "readback exposes complete updated policy" "$RESPONSE" "policy" "$updated"

    api_put "$path" "$body"
    assert_status "stale policy replacement is rejected" "409"
    assert_json_eq "stale write has explicit conflict error" "$RESPONSE" "error" "delivery_policy_version_conflict"
    api_get "$path"
    assert_status "human reads policy after stale write" "200"
    assert_json_eq "conflict does not increment version" "$RESPONSE" "version" "$next_version"
    assert_json_eq "conflict does not alter policy" "$RESPONSE" "policy" "$updated"

    api_put "$path" "$restore_body"
    assert_status "human restores original policy" "200"
    api_get "$path"
    assert_status "human verifies restored policy" "200"
    assert_json_eq "restoration increments version again" "$RESPONSE" "version" "$((next_version + 1))"
    assert_json_eq "original policy is restored for following stories" "$RESPONSE" "policy" "$original"
}

json_path() {
    local json="$1" path="$2"
    printf '%s' "$json" | python3 -c '
import json, sys
try:
    value = json.load(sys.stdin)
    for part in sys.argv[1].split("."):
        value = value[int(part)] if isinstance(value, list) else value[part]
    if value is None:
        print("")
    elif isinstance(value, (dict, list)):
        print(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    else:
        print(value)
except Exception:
    print("")
' "$path"
}

urlencode() {
    python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$1"
}

wait_for_mock_provider_method() {
    local method="$1" payload request
    for _ in $(seq 1 100); do
        payload=$(curl --noproxy '*' -fsS \
            "$(mock_view_base_url)/control/provider/requests" 2>/dev/null || true)
        request=$(printf '%s' "$payload" | python3 -c '
import json,sys
try:
    target=sys.argv[1]
    requests=json.load(sys.stdin).get("requests", [])
    match=next((item for item in requests if item.get("body", {}).get("method") == target), None)
    print(json.dumps(match, separators=(",", ":")) if match else "")
except Exception:
    print("")
' "$method")
        if [[ -n "$request" ]]; then
            printf '%s\n' "$request"
            return 0
        fi
        sleep 0.05
    done
    return 1
}

wait_for_event_webhook_type() {
    local event_type="$1" group_id="$2" payload request
    for _ in $(seq 1 200); do
        payload=$(curl --noproxy '*' -fsS \
            "$(mock_view_base_url)/control/event-webhook/requests" 2>/dev/null || true)
        request=$(printf '%s' "$payload" | python3 -c '
import json,sys
try:
    event_type=sys.argv[1]
    group_id=sys.argv[2]
    requests=json.load(sys.stdin).get("requests", [])
    match=next((item for item in requests
        if item.get("body", {}).get("event_type") == event_type
        and item.get("body", {}).get("scope", {}).get("group_id") == group_id), None)
    print(json.dumps(match, separators=(",", ":")) if match else "")
except Exception:
    print("")
' "$event_type" "$group_id")
        if [[ -n "$request" ]]; then
            printf '%s\n' "$request"
            return 0
        fi
        sleep 0.05
    done
    return 1
}

wait_for_mock_judge_start() {
    local payload started
    for _ in $(seq 1 100); do
        payload=$(curl --noproxy '*' -fsS \
            "$(mock_view_base_url)/control/judge/status" 2>/dev/null || true)
        started=$(json_path "$payload" "started")
        [[ "$started" == "True" || "$started" == "true" ]] && return 0
        sleep 0.05
    done
    return 1
}

state_machine_graph_node_field() {
    local graph="$1" node_id="$2" field="$3"
    printf '%s' "$graph" | python3 -c '
import json,sys
try:
    data=json.load(sys.stdin)
    node=next(item for item in data.get("nodes", []) if item.get("node_id") == sys.argv[1])
    value=node.get(sys.argv[2])
    print("" if value is None else value)
except Exception:
    print("")
' "$node_id" "$field"
}

wait_for_graph_node_sub_status() {
    local run_id="$1" node_id="$2" expected="$3" graph actual
    for _ in $(seq 1 100); do
        graph=$(curl --noproxy '*' -fsS \
            -H "X-Mock-User-Id: $BCS_MOCK_USER_ID" \
            -H "X-Mock-Nick-Name: $BCS_MOCK_USER_NICK_NAME" \
            "${BCS_API_BASE_URL}/state-machine-runs/${run_id}/graph" 2>/dev/null || true)
        actual=$(state_machine_graph_node_field "$graph" "$node_id" "sub_status")
        if [[ "$actual" == "$expected" ]]; then
            printf '%s\n' "$graph"
            return 0
        fi
        sleep 0.05
    done
    return 1
}

wait_for_state_machine_status() {
    local run_id="$1" expected="$2" view actual
    for _ in $(seq 1 100); do
        view=$(curl --noproxy '*' -fsS \
            -H "X-Mock-User-Id: $BCS_MOCK_USER_ID" \
            -H "X-Mock-Nick-Name: $BCS_MOCK_USER_NICK_NAME" \
            "${BCS_API_BASE_URL}/state-machine-runs/${run_id}" 2>/dev/null || true)
        actual=$(json_path "$view" "run.status")
        if [[ "$actual" == "$expected" ]]; then
            printf '%s\n' "$view"
            return 0
        fi
        sleep 0.05
    done
    return 1
}

provider_callback_with_timeout() {
    local provider_id="$1" runtime_token="$2" body="$3"
    local curl_args=(--noproxy '*' -s -o "$_RESPONSE_FILE" -D "$_RESPONSE_HEADERS_FILE"
        -w '%{http_code}' --max-time 1 -X POST
        -H "X-BCN-Provider-Id: ${provider_id}"
        -H "Authorization: Bearer ${runtime_token}"
        -H "Content-Type: application/json"
        -d "$body")
    HTTP_STATUS=$(curl "${curl_args[@]}" "${BCS_API_BASE_URL}/bot/events" 2>/dev/null) || HTTP_STATUS="000"
    RESPONSE=$(cat "$_RESPONSE_FILE")
    RESPONSE_HEADERS=$(cat "$_RESPONSE_HEADERS_FILE")
}

# User story: A signed-in user opens Avernet and prepares an owned agent for use.
#
# Flow:
#   Open the platform -> load advertised assets -> inspect the current identity
#   -> browse the agent directory -> register an agent -> onboard and review it
#   -> read it back -> remove the temporary agent.
#
# Critical assertions:
#   - Platform, manifest, asset, and identity contracts are complete and consistent.
#   - Registration returns usable credentials and onboarding persists capabilities.
#   - Administrative review is observable through an independent read-back.
#   - Removing the agent makes subsequent lookup return 404.
story_user_prepares_agent_network() {
    info "Story: user opens Avernet, inspects identity, and registers an owned agent"
    _story_platform_entrypoints || return
    test_actor_list
    test_actor_search
    test_actor_put_status
    test_bots_my
    test_bots_paged
    test_bots_query
    _story_register_and_onboard_owned_agent || return
}

_story_platform_entrypoints() {
    api_get "/health"
    require_status "platform health returns 200" "200" || return
    assert_json_eq "health status is ok" "$RESPONSE" "status" "ok"
    assert_json_eq "health service is bcs" "$RESPONSE" "service" "bcs"

    api_get "/manifest"
    require_status "manifest returns 200" "200" || return
    assert_json_eq "manifest schema version is 1" "$RESPONSE" "schema_version" "1"
    assert_json_not_empty "manifest environment is present" "$RESPONSE" "env"
    assert_json_not_empty "manifest exposes at least one bundle" "$RESPONSE" "bundles.0.name"
    local asset_url
    asset_url=$(json_path "$RESPONSE" "bundles.0.url")
    assert_not_empty "manifest bundle has an asset URL" "$asset_url"
    [[ -n "$asset_url" ]] || return

    if [[ "$asset_url" =~ ^https?:// ]]; then
        # Absolute URL (external CDN): api_get would prefix it with the
        # BCS base URL and return 000. Fetch directly instead.
        local asset_hdr
        asset_hdr="$(mktemp)"
        RESPONSE="$(curl -sS --max-time 60 -D "$asset_hdr" "$asset_url")" \
            && HTTP_STATUS="$(awk 'NR==1 {print $2}' "$asset_hdr")" \
            || HTTP_STATUS="000"
        RESPONSE_HEADERS="$(cat "$asset_hdr")"; rm -f "$asset_hdr"
    else
        api_get "$asset_url"
    fi
    require_status "advertised manifest asset is downloadable" "200" || return
    assert_contains "manifest asset uses JavaScript content type" "$RESPONSE_HEADERS" "application/javascript"
    local asset_bytes
    asset_bytes=$(printf '%s' "$RESPONSE" | wc -c | tr -d ' ')
    if [[ "$asset_bytes" -gt 1000 ]]; then
        pass "manifest asset is non-trivial (${asset_bytes} bytes)"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "manifest asset is unexpectedly small (${asset_bytes} bytes)"
        TESTS_FAILED=$((TESTS_FAILED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    api_get "/me"
    require_status "current identity returns 200" "200" || return
    assert_json_eq "current user_id matches mock identity" "$RESPONSE" "user_id" "$BCS_MOCK_USER_ID"
    assert_json_eq "current actor UUID is derived from staff id" "$RESPONSE" "actor_uuid" "human_${BCS_MOCK_USER_ID}"
    assert_json_eq "current nickname matches mock identity" "$RESPONSE" "nick_name" "$BCS_MOCK_USER_NICK_NAME"

    api_get "/me/repair-info"
    require_status "identity repair inspection returns 200" "200" || return
    assert_json_eq "repair inspection succeeds" "$RESPONSE" "ok" "true"
    assert_json_eq "repair inspection targets current actor" "$RESPONSE" "actor_uuid" "human_${BCS_MOCK_USER_ID}"

    api_get "/admin/secret/e2e-missing-secret"
    if [[ "${BCS_E2E_SECRET_ORIGIN:-loopback}" == remote ]]; then
        require_status "remote secret access is forbidden" "403" || return
        assert_json_eq "remote lookup stops at the loopback guard" "$RESPONSE" "error" "loopback_only"
    else
        require_status "enabled local env secret backend reports a missing value as 404" "404" || return
        assert_json_eq "missing env secret has stable error code" "$RESPONSE" "error" "not_found"
    fi
}

# Unlike require_status and assert_json_eq, never print a fixture response or
# mismatched field: even an error can echo a token, header or onboarding URL.
_story_fixture_require_ok() {
    assert_status "$1" "200"
    [[ "$HTTP_STATUS" = "200" ]]
}

_story_fixture_field_eq() {
    local desc="$1" json="$2" path="$3" expected="$4"
    assert_ok "$desc" test "$(json_path "$json" "$path")" = "$expected"
}

_story_register_and_onboard_owned_agent() {
    local bot_name="story-agent-$$-$(date +%s)" BOT_FIXTURE_TOKEN=""
    bot_fixture_create "$bot_name" || return 1
    local bot_uuid="$BOT_FIXTURE_UUID"

    api_request_headers POST "/bots/onboard" \
        "{\"name\":\"${bot_name}\",\"summary\":\"Story-owned support agent\",\"domains\":[\"support\"],\"skills\":[\"triage\"],\"scopes\":[\"local\"]}" \
        "X-BCS-Bot-Token: ${BOT_FIXTURE_TOKEN}"
    _story_fixture_require_ok "new agent onboards its capabilities" || return 1
    _story_fixture_field_eq "onboard response identifies the new agent" "$RESPONSE" "bot_uuid" "$bot_uuid"
    _story_fixture_field_eq "onboard response confirms persistence" "$RESPONSE" "onboarded" "True"
    _story_fixture_field_eq "onboard response keeps the chosen name" "$RESPONSE" "name" "$bot_name"

    api_get "/onboard/url?token=$(urlencode "$BOT_FIXTURE_TOKEN")&name=$(urlencode "$bot_name")&summary=$(urlencode "Story-owned support agent")"
    _story_fixture_require_ok "user can obtain the browser onboarding URL" || return 1
    local onboard_url
    onboard_url=$(json_path "$RESPONSE" "onboard_url")
    assert_not_empty "browser onboarding URL is present" "$onboard_url"
    assert_contains "browser onboarding URL contains the registration path" "$onboard_url" "/bcn/register"

    local admin_name="${bot_name}-admin"
    api_post "/admin/bots/onboard" \
        "{\"bot_id\":\"${bot_uuid}\",\"name\":\"${admin_name}\",\"summary\":\"Admin-reviewed agent\",\"domains\":[\"support\"],\"skills\":[\"triage\"],\"scopes\":[\"local\"]}"
    _story_fixture_require_ok "administrator can re-onboard the owned agent" || return 1
    _story_fixture_field_eq "admin onboard targets the same bot" "$RESPONSE" "bot_uuid" "$bot_uuid"
    _story_fixture_field_eq "admin onboard persists the reviewed name" "$RESPONSE" "name" "$admin_name"

    api_get "/bots/${bot_uuid}"
    _story_fixture_require_ok "onboarded agent is queryable" || return 1
    _story_fixture_field_eq "stored capability name matches admin review" "$RESPONSE" "capabilities.name" "$admin_name"
    bot_fixture_delete "$bot_uuid" || return 1
}

# User story: Agents establish and manage trusted collaboration relationships.
#
# Flow:
#   Befriend a public agent -> request access to a protected agent -> accept it
#   -> submit another protected request -> reject it -> inspect friends via API
#   and CLI.
#
# Critical assertions:
#   - Public friendship becomes visible without a pending approval step.
#   - Protected requests expose a concrete pending request that can be accepted.
#   - A rejected request never creates a friendship.
#   - API and CLI friend lists contain the expected agents after each decision.
story_user_builds_trusted_team() {
    info "Story: agents establish, accept, reject, and inspect trust relationships"
    test_friend_auto_accept_public
    test_friend_request_accept_protected
    test_friend_request_reject_protected
    test_list_friends
    test_friend_flow_via_cli
}

# User story: A user forms and operates an incident-response collaboration group.
#
# Flow:
#   Create a group -> manage members and visibility -> configure participant mode,
#   workspace, routing, and service settings -> exchange persistent and live messages
#   -> process an agent callback -> mark the group inactive -> terminate and delete it.
#
# Critical assertions:
#   - Membership, labels, visibility, and participant identity changes are exact.
#   - Workspace and routing updates survive an independent read-back.
#   - Messages and callbacks produce routing or delivery results for the same group.
#   - Deleted groups return 404.
story_user_operates_group_workspace() {
    info "Story: a user forms a team, configures its workspace, and collaborates"
    # Reuse stable CRUD/CLI steps as implementation details of this story.
    test_create_group
    test_create_group_with_members
    test_get_group_detail
    test_patch_group
    test_list_groups
    test_add_member
    test_remove_member
    test_update_group_label
    test_update_group_visibility
    test_group_create_via_cli
    test_group_add_member_via_cli
    test_group_get_via_cli
    test_group_fuse_via_cli
    _story_group_metadata_without_workspace || return
}

_story_group_metadata_without_workspace() {
    local body
    body="{\"driver_bot\":\"${BOT_CEO_UUID}\",\"label\":\"Incident response room\",\"participants\":[{\"bot_uuid\":\"${BOT_CEO_UUID}\",\"role\":\"driver\"},{\"bot_uuid\":\"${BOT_PM_UUID}\",\"role\":\"consultant\"},{\"bot_uuid\":\"${BOT_ENG_UUID}\",\"role\":\"consultant\"}]}"
    local group_id="" _create_rc=0
    _bot_mutating=true
    bot_post "/groups" CEO "$body"
    if require_status "driver creates the incident response group" "200"; then
        group_id=$(json_path "$RESPONSE" "id")
        assert_not_empty "incident response group has an id" "$group_id"
        if [[ -n "$group_id" ]]; then
            group_fixture_track "$group_id" "$BOT_CEO_UUID" || _create_rc=1
        else
            _create_rc=1
        fi
    else
        _create_rc=1
    fi
    _bot_finish_mutation
    [[ $_create_rc -eq 0 ]] || return

    api_get "/groups/${group_id}"
    require_status "user reads the incident response group" "200" || return
    assert_json_eq "incident response group keeps its label" "$RESPONSE" "label" "Incident response room"

    bot_put "/groups/${group_id}/participants/${BOT_ENG_UUID}/mode" ENG '{"mode":"muted"}'
    require_status "participant mutes itself" "200" || return
    assert_json_eq "participant mode is muted" "$RESPONSE" "data.mode" "muted"
    assert_json_eq "participant mode response identifies the actor" "$RESPONSE" "data.actor_id" "$BOT_ENG_UUID"

    api_put "/groups/${group_id}/workspace" \
        '{"decisions":[],"notes":[],"tasks":[],"audit_log":[]}'
    require_status "deprecated group workspace writes are unavailable" "404" || return

    api_get "/groups/${group_id}/workspace"
    require_status "deprecated group workspace reads are unavailable" "404" || return

    bot_put "/groups/${group_id}/routing-policy" CEO \
        "{\"mode\":\"structured\",\"default_bot_final_delivery\":\"inject_observers\",\"sender_routes\":{\"${BOT_CEO_UUID}\":[\"${BOT_PM_UUID}\"]}}"
    require_status "driver configures structured routing" "200" || return
    assert_json_eq "routing mode is persisted" "$RESPONSE" "routing_policy.mode" "structured"
    assert_json_eq "default delivery is persisted" "$RESPONSE" "routing_policy.default_bot_final_delivery" "inject_observers"

    api_patch "/groups/${group_id}/settings" '{"service_spec":{"max_concurrency":2}}'
    require_status "retired group policy settings return Gone" "410" || return
    assert_json_eq "retired policy is identified" "$RESPONSE" "error" "service_policy_retired"

    api_post "/groups/${group_id}/messages" \
        "{\"sender\":\"${BOT_CEO_UUID}\",\"content\":\"Please validate the hotfix\",\"message_type\":\"bot\",\"role\":\"user\"}"
    require_status "human posts a persistent group message" "200" || return
    assert_json_not_empty "persistent message receives an id" "$RESPONSE" "message_id"
    assert_json_not_empty "persistent message records routing targets" "$RESPONSE" "routed_to"

    bot_post "/groups/${group_id}/chat" CEO \
        "{\"message\":\"@产品经理 please coordinate the release\",\"from\":\"${BOT_CEO_UUID}\"}"
    require_status "driver sends a live group chat message" "200" || return
    assert_json_eq "group chat response identifies the group" "$RESPONSE" "group_id" "$group_id"
    assert_json_not_empty "group chat reports delivery results" "$RESPONSE" "delivery_results"

    api_post "/groups/${group_id}/callback" \
        "{\"message\":\"Engineering validation finished\",\"mentions\":[\"${BOT_CEO_UUID}\"],\"metadata\":{\"source\":\"e2e\"}}"
    require_status "agent callback is delivered into the group" "200" || return
    assert_json_eq "callback response identifies the group" "$RESPONSE" "group_id" "$group_id"
    assert_json_not_empty "callback reports delivery results" "$RESPONSE" "delivery_results"

    bot_put "/groups/${group_id}/status" CEO '{"status":"inactive"}'
    require_status "driver marks the incident group inactive" "200" || return
    assert_json_eq "status change identifies the driver" "$RESPONSE" "changed_by" "$BOT_CEO_UUID"
    api_get "/groups/${group_id}"
    require_status "user reads the inactive group" "200" || return
    assert_json_eq "group status persists as inactive" "$RESPONSE" "status" "inactive"

    bot_post "/groups/${group_id}/terminate" CEO
    require_status "driver terminates the incident group" "200" || return
    assert_json_eq "termination identifies the group" "$RESPONSE" "group_id" "$group_id"
    assert_json_eq "termination confirms completion" "$RESPONSE" "session.status" "completed"

    api_delete "/groups/${group_id}?bot_id=${BOT_CEO_UUID}"
    require_status "driver closes the temporary incident group" "200" || return
    assert_json_eq "group deletion confirms the id" "$RESPONSE" "id" "$group_id"
    api_get "/groups/${group_id}"
    require_status "closed incident group is gone" "404" || return
}

# User story: A team creates, shares, completes, and invokes collaboration sessions.
#
# Flow:
#   Create a group session -> list and inspect it -> share group/session invitations
#   -> join them -> manage session members and messages -> complete a chat session
#   -> expose the group as a service -> invoke and inspect a service session -> clean up
#   -> collect and uncollect a session and list collected sessions.
#
# Critical assertions:
#   - Invite tokens lead to the intended group or session and created sessions are queryable.
#   - Completion status and output survive an independent read-back.
#   - Service sessions preserve kind, group, title, and caller isolation.
#   - Cross-caller reads and use of the wrong completion API are rejected with 403.
#   - Collection (collect/uncollect/list) follows per-bot isolation and idempotency.
story_user_runs_and_shares_sessions() {
    info "Story: a team creates, shares, completes, and invokes collaboration sessions"
    _story_connect_with_group_session_jwt || return
    test_group_session_via_cli
    test_group_invite_link
    test_session_invite_link
    test_bot_groups_of_bot
    test_session_invite_join
    test_session_lifecycle
    _story_complete_and_invoke_sessions || return
    # 收藏 (collection): a participant bot collects / uncollects a session and
    # lists collected sessions; non-participant collect is rejected. Exercises
    # POST/DELETE /sessions/{sid}/collect and the collected=true list filter.
    test_session_collection
}

_story_connect_with_group_session_jwt() {
    info "Public collaboration API: authenticate, manage a session, and complete the WebSocket Upgrade"
    local public_prefix signing_key principal probe
    public_prefix="/openapi/v1/collaboration"
    signing_key="${AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE:-avernet-dev-signing-key-NOT-FOR-PROD}"
    probe="${SCRIPT_DIR}/group_session_ws_probe.py"
    if ! principal=$(python3 "$probe" principal \
        --user-id "$BCS_MOCK_USER_ID" \
        --username "$BCS_MOCK_USER_NICK_NAME" \
        --tenant "bcs-e2e" \
        --signing-key "$signing_key"); then
        fail "Gateway Principal generation failed"
        TESTS_FAILED=$((TESTS_FAILED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        return
    fi

    _api_request GET "${public_prefix}/groups?view_bot_id=${BOT_PM_UUID}&kind=all"
    require_status "public collaboration API rejects a missing Gateway Principal" "401" || true
    assert_json_eq "missing Principal uses the stable error envelope" \
        "$RESPONSE" "data.error_code" "unauthenticated"

    api_request_headers POST "${public_prefix}/groups" \
        "{\"group_kind\":\"dm\",\"target_actor_id\":\"${BOT_PM_UUID}\",\"originator\":\"untrusted\"}" \
        "X-Avernet-Principal: ${principal}"
    require_status "public collaboration API rejects unknown request fields" "400" || true
    assert_json_eq "invalid public request uses the stable error envelope" \
        "$RESPONSE" "data.error_code" "invalid_request"

    api_request_headers GET "${public_prefix}/bots/mine?limit=20" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "authenticated human lists owned bots through the public API" "200" || true

    api_request_headers POST "${public_prefix}/bots/query" \
        "{\"bot_ids\":[\"${BOT_PM_UUID}\",\"${BOT_ENG_UUID}\"]}" \
        "X-Avernet-Principal: ${principal}"
    require_status "authenticated human queries collaboration bots through the public API" "200" || true

    api_request_headers GET "${public_prefix}/bots/${BOT_PM_UUID}" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "authenticated human reads a collaboration bot through the public API" "200" || true
    assert_json_eq "public bot read identifies product manager" \
        "$RESPONSE" "data.bot_id" "$BOT_PM_UUID"

    local group_body group_id="" _create_rc=0
    group_body="{\"group_kind\":\"normal\",\"name\":\"JWT connection E2E\",\"context\":\"Validate the public collaboration connection\",\"driver_bot_uuid\":\"${BOT_PM_UUID}\",\"participants\":[{\"actor_id\":\"${BOT_PM_UUID}\",\"role\":\"driver\"},{\"actor_id\":\"${BOT_ENG_UUID}\",\"role\":\"consultant\"}],\"collaboration\":{\"strategy\":\"chat\",\"delivery_policy\":{\"bot_final_delivery\":\"send_to_driver\"}}}"
    _bot_mutating=true
    api_request_headers POST "${public_prefix}/groups" "$group_body" \
        "X-Avernet-Principal: ${principal}"
    if require_status "human creates a collaboration group through the public API" "201"; then
        group_id=$(json_path "$RESPONSE" "data.group_id")
        assert_not_empty "public collaboration group has an id" "$group_id"
        if [[ -n "$group_id" ]]; then
            group_fixture_track "$group_id" "$BOT_PM_UUID" || _create_rc=1
        else
            _create_rc=1
        fi
    else
        _create_rc=1
    fi
    _bot_finish_mutation
    [[ $_create_rc -eq 0 ]] || return

    api_request_headers GET "${public_prefix}/groups?view_bot_id=${BOT_PM_UUID}&kind=all&membership=direct&limit=20" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "human lists collaboration groups through the public API" "200" || true

    api_request_headers GET "${public_prefix}/groups/${group_id}" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "human reads the collaboration group through the public API" "200" || true
    assert_json_eq "public group read keeps the created id" \
        "$RESPONSE" "data.group_id" "$group_id"

    api_request_headers PATCH "${public_prefix}/groups/${group_id}" \
        '{"name":"JWT connection E2E updated"}' \
        "X-Avernet-Principal: ${principal}"
    require_status "human updates the collaboration group through the public API" "200" || true
    assert_json_eq "public group update keeps the new name" \
        "$RESPONSE" "data.name" "JWT connection E2E updated"

    local session_body session_id
    session_body="{\"title\":\"JWT connection E2E\",\"input\":{\"query\":\"Validate the public WebSocket connection\"}}"
    api_request_headers POST "${public_prefix}/groups/${group_id}/sessions" "$session_body" \
        "X-Avernet-Principal: ${principal}"
    if ! require_status "human creates a session through the public API" "201"; then
        api_request_headers DELETE "${public_prefix}/groups/${group_id}" "" \
            "X-Avernet-Principal: ${principal}"
        return
    fi
    session_id=$(json_path "$RESPONSE" "data.session_id")
    assert_not_empty "public collaboration session has an id" "$session_id"
    if [[ -z "$session_id" ]]; then
        api_request_headers DELETE "${public_prefix}/groups/${group_id}" "" \
            "X-Avernet-Principal: ${principal}"
        return
    fi

    api_request_headers GET "${public_prefix}/groups/${group_id}/sessions?limit=20" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "human lists group sessions through the public API" "200" || true

    api_request_headers GET "${public_prefix}/sessions/${session_id}" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "human reads the collaboration session through the public API" "200" || true
    assert_json_eq "public session read keeps the created id" \
        "$RESPONSE" "data.session_id" "$session_id"

    api_request_headers PATCH "${public_prefix}/sessions/${session_id}" \
        '{"title":"JWT connection E2E updated"}' \
        "X-Avernet-Principal: ${principal}"
    require_status "human updates the collaboration session through the public API" "200" || true
    assert_json_eq "public session update keeps the new title" \
        "$RESPONSE" "data.title" "JWT connection E2E updated"

    api_request_headers GET \
        "${public_prefix}/sessions/${session_id}/messages?limit=50&view_bot_id=${BOT_PM_UUID}" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "human reads session messages through the public API" "200" || true

    api_request_headers POST \
        "${public_prefix}/sessions/${session_id}/token" \
        "" \
        "X-Avernet-Principal: ${principal}"
    if ! require_status "authenticated human obtains a session connection JWT" "200"; then
        api_request_headers DELETE "${public_prefix}/sessions/${session_id}" "" \
            "X-Avernet-Principal: ${principal}"
        api_request_headers DELETE "${public_prefix}/groups/${group_id}" "" \
            "X-Avernet-Principal: ${principal}"
        return
    fi
    local response_headers connection_token
    response_headers=$(printf '%s' "$RESPONSE_HEADERS" | tr '[:upper:]' '[:lower:]')
    assert_contains "session connection JWT response disables caching" \
        "$response_headers" "cache-control: no-store"
    connection_token=$(json_path "$RESPONSE" "data.token")
    assert_not_empty "session connection JWT is present" "$connection_token"
    if [[ -z "$connection_token" ]]; then
        api_request_headers DELETE "${public_prefix}/sessions/${session_id}" "" \
            "X-Avernet-Principal: ${principal}"
        api_request_headers DELETE "${public_prefix}/groups/${group_id}" "" \
            "X-Avernet-Principal: ${principal}"
        return
    fi

    local websocket_base
    case "$BCS_API_BASE_URL" in
        http://*) websocket_base="ws://${BCS_API_BASE_URL#http://}" ;;
        *)
            fail "session connection E2E requires an http:// BCS base URL"
            TESTS_FAILED=$((TESTS_FAILED + 1))
            TESTS_TOTAL=$((TESTS_TOTAL + 1))
            api_request_headers DELETE "${public_prefix}/sessions/${session_id}" "" \
                "X-Avernet-Principal: ${principal}"
            api_request_headers DELETE "${public_prefix}/groups/${group_id}" "" \
                "X-Avernet-Principal: ${principal}"
            return
            ;;
    esac
    if python3 "$probe" websocket \
        --url "${websocket_base}/openapi/v1/collaboration/messages/ws?token=${connection_token}"; then
        pass "valid session JWT completes the public WebSocket Upgrade"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "valid session JWT did not complete the public WebSocket Upgrade"
        TESTS_FAILED=$((TESTS_FAILED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    api_request_headers DELETE "${public_prefix}/sessions/${session_id}" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "human deletes the collaboration session through the public API" "200" || true
    assert_json_eq "public session deletion is acknowledged" \
        "$RESPONSE" "data.deleted" "true"

    api_request_headers DELETE "${public_prefix}/groups/${group_id}" "" \
        "X-Avernet-Principal: ${principal}"
    require_status "human deletes the collaboration group through the public API" "200" || true
    assert_json_eq "public group deletion is acknowledged" \
        "$RESPONSE" "data.deleted" "true"
}

_story_complete_and_invoke_sessions() {
    local group_body group_id="" _create_rc=0
    group_body="{\"driver_bot\":\"${BOT_PM_UUID}\",\"label\":\"Release service\",\"participants\":[{\"bot_uuid\":\"${BOT_PM_UUID}\",\"role\":\"driver\"},{\"bot_uuid\":\"${BOT_ENG_UUID}\",\"role\":\"worker\"}]}"
    _bot_mutating=true
    bot_post "/groups" PM "$group_body"
    if require_status "product manager creates a release service group" "200"; then
        group_id=$(json_path "$RESPONSE" "id")
        assert_not_empty "release service group has an id" "$group_id"
        if [[ -n "$group_id" ]]; then
            group_fixture_track "$group_id" "$BOT_PM_UUID" || _create_rc=1
        else
            _create_rc=1
        fi
    else
        _create_rc=1
    fi
    _bot_finish_mutation
    [[ $_create_rc -eq 0 ]] || return

    local session_id
    session_id=$(_api_create_session "$group_id" "Release sign-off")
    assert_not_empty "release sign-off session is created" "$session_id"
    [[ -n "$session_id" ]] || return

    # An ordinary (queue-disabled) session remains usable with the additive
    # status API. The API must not fabricate a delivery or cancel a legacy run
    # when the requested canonical message does not exist.
    bot_get "/openapi/v1/collaboration/messages/not-a-message/deliveries?session_id=${session_id}" PM
    require_status "participant can inspect an unmanaged message without fabricated queue state" "200" || return
    assert_eq "unmanaged message has no delivery rows" "$RESPONSE" "[]"
    bot_post "/openapi/v1/collaboration/sessions/${session_id}/message-deliveries/query" PM '{"message_ids":["not-a-message"]}'
    require_status "participant can batch-query delivery state" "200" || return
    assert_eq "batch query does not fabricate delivery rows" "$RESPONSE" "[]"
    bot_post "/openapi/v1/collaboration/messages/not-a-message/deliveries/not-a-delivery/cancel" PM "{\"session_id\":\"${session_id}\"}"
    require_status "target cancellation rejects a missing canonical message" "400" || return
    bot_post "/openapi/v1/collaboration/messages/not-a-message/deliveries/cancel" PM "{\"session_id\":\"${session_id}\"}"
    require_status "message cancellation rejects a missing canonical message" "400" || return
    bot_post "/openapi/v1/collaboration/messages/not-a-message/deliveries/not-a-delivery/resolve" PM \
        "{\"session_id\":\"${session_id}\",\"expected_state_version\":3,\"resolution\":\"confirmed_not_sent\",\"reason\":\"Bot must not manually release uncertain work\"}"
    require_status "Bot cannot use Human-only manual queue resolution" "403" || return

    bot_post "/sessions/${session_id}/complete" PM \
        '{"output":{"summary":"release approved"}}'
    require_status "group driver completes the sign-off session" "200" || return
    assert_json_eq "completed session status is completed" "$RESPONSE" "status" "completed"
    assert_json_eq "completed session stores its output" "$RESPONSE" "output.summary" "release approved"

    api_get "/sessions/${session_id}"
    require_status "completed session can be read back" "200" || return
    assert_json_eq "read-back keeps completed status" "$RESPONSE" "status" "completed"
    assert_json_eq "read-back keeps completion output" "$RESPONSE" "output.summary" "release approved"

    bot_post "/services/${group_id}/sessions" PM \
        '{"caller_id":"release-pipeline-1","session_title":"Automated release audit","input":{"commit":"abc123"},"meta":{"source":"e2e"}}'
    require_status "release pipeline starts a service session" "202" || return
    local service_session_id
    service_session_id=$(json_path "$RESPONSE" "session_id")
    assert_not_empty "service invocation returns a session id" "$service_session_id"
    assert_json_eq "service invocation uses the service session kind" "$RESPONSE" "session_kind" "service_invocation"
    [[ -n "$service_session_id" ]] || return

    bot_get "/services/${group_id}/sessions/${service_session_id}" PM
    require_status "service caller reads its own session" "200" || return
    assert_json_eq "service session belongs to the release group" "$RESPONSE" "group_id" "$group_id"
    assert_json_eq "service session preserves the title" "$RESPONSE" "session_title" "Automated release audit"

    bot_get "/services/${group_id}/sessions/${service_session_id}" CEO
    require_status "different bot cannot read another caller's service session" "403" || return
    assert_json_eq "service session caller isolation returns forbidden" "$RESPONSE" "error" "forbidden"

    bot_post "/sessions/${service_session_id}/complete" PM '{"output":{"summary":"wrong endpoint"}}'
    require_status "service session rejects the chat-session completion API" "403" || return
    assert_json_eq "service completion guardrail returns forbidden" "$RESPONSE" "error" "forbidden"
    assert_contains "service completion guardrail identifies the wrong endpoint" "$RESPONSE" "service sessions cannot be completed via this endpoint"

    api_delete "/sessions/${session_id}?bot_id=${BOT_PM_UUID}"
    require_status "completed chat session is cleaned up" "200" || return
    api_delete "/sessions/${service_session_id}?bot_id=$(urlencode "bot:${BOT_PM_UUID}")"
    require_status "service session is cleaned up by its creator" "200" || return

    api_delete "/groups/${group_id}?bot_id=${BOT_PM_UUID}"
    require_status "release service group is cleaned up" "200" || return

    bot_get "/sessions/${session_id}" PM
    require_status "completed chat session is removed from service" "404" || return
    bot_get "/sessions/${service_session_id}" PM
    require_status "service session is removed from service" "404" || return
    api_get "/groups/${group_id}"
    require_status "release service group is removed from service" "404" || return
}

# User story: One agent starts, observes, and cancels a direct conversation with another.
#
# Flow:
#   Start an asynchronous chat -> inspect its run
#   -> cancel the run -> inspect the terminal state.
#
# Critical assertions:
#   - Async start returns stable run/session identifiers for the requested target agent.
#   - Run lookup preserves identity and exposes lifecycle state.
#   - Cancellation is acknowledged and remains terminal on a later read.
story_user_has_direct_agent_conversation() {
    info "Story: an agent starts a direct async conversation, inspects it, and cancels it"
    test_bot_chat_async

    bot_post "/bots/${BOT_PM_UUID}/chat-async" CEO \
        '{"message":"Prepare a release checklist","timeout_ms":60000,"tags":["e2e","release"]}'
    require_status "agent starts an asynchronous direct conversation" "202" || return
    local run_id session_id
    run_id=$(json_path "$RESPONSE" "run_id")
    session_id=$(json_path "$RESPONSE" "session_id")
    assert_not_empty "async conversation returns a run id" "$run_id"
    assert_not_empty "async conversation returns a session id" "$session_id"
    assert_json_eq "async conversation targets product manager" "$RESPONSE" "bot_uuid" "$BOT_PM_UUID"
    [[ -n "$run_id" ]] || return

    bot_get "/chat/runs/${run_id}" CEO
    require_status "caller reads its direct chat run" "200" || return
    assert_json_eq "chat run read-back keeps run id" "$RESPONSE" "run_id" "$run_id"
    assert_json_not_empty "chat run exposes current state" "$RESPONSE" "state"

    bot_post "/chat/runs/${run_id}/cancel" CEO
    require_status "caller cancels the direct chat run" "200" || return
    assert_json_eq "chat run cancellation is acknowledged" "$RESPONSE" "cancelled" "true"
    assert_json_eq "cancelled chat run has cancelled state" "$RESPONSE" "state" "cancelled"

    bot_get "/chat/runs/${run_id}" CEO
    require_status "caller reads the cancelled chat run" "200" || return
    assert_json_eq "cancelled run stays cancelled" "$RESPONSE" "state" "cancelled"
    assert_json_eq "cancelled run is terminal" "$RESPONSE" "is_terminal" "true"

    # Cleanup the direct-conversation Session created by the asynchronous chat.
    # Cancelling a direct chat run may already have finalized that Session. Both
    # an explicit 200 delete and a subsequent 404 prove that no live Session is
    # left behind; any other delete status must fail the story.
    api_delete "/sessions/${session_id}?bot_id=${BOT_CEO_UUID}"
    case "$HTTP_STATUS" in
        200)
            require_status "direct conversation session is explicitly cleaned up" "200" || return
            ;;
        404)
            require_status "direct conversation cancellation already removed its Session" "404" || return
            ;;
        *)
            require_status "direct conversation cleanup request is valid" "200" || return
            ;;
    esac
    api_get "/sessions/${session_id}"
    require_status "direct conversation cleanup is finalized" "404" || return
}

source "$(dirname "${BASH_SOURCE[0]}")/stories_provider_collaboration.sh"

# User story: A user validates channel behavior before an external provider is installed.
#
# Flow:
#   Attempt to create a binding -> inspect all and target-scoped bindings -> pause
#   and delete a missing binding through the disabled bridge -> inspect bindings again.
#
# Critical assertions:
#   - Binding creation fails with the explicit disabled-bridge bad-request contract.
#   - Full and target-scoped binding reads always expose a well-formed items array.
#   - Disabled-bridge pause and delete follow their documented no-op acknowledgements.
#   - No phantom binding appears after the rejected and no-op operations.
story_user_validates_external_channel_setup() {
    info "Story: user validates channel setup before a provider is installed"

    api_post "/channels/bindings" \
        "{\"channel_type\":\"e2e-uninstalled-channel\",\"account_ref\":\"account-$$\",\"target\":{\"bot\":{\"bot_id\":\"${BOT_CEO_UUID}\"}},\"outbound_visibility\":\"full_transcript\",\"env\":\"local\",\"config\":{\"mode\":\"story\"}}"
    require_status "binding an uninstalled channel provider is rejected" "400" || return
    assert_json_eq "disabled channel setup returns bad_request" "$RESPONSE" "code" "bad_request"
    # Accept both the fully-disabled bridge and the enabled-bridge-missing-provider
    # contract: both are designed rejections compatible with preprod deployment.
    if [[ "$RESPONSE" == *"channel bridge is disabled"* || "$RESPONSE" == *"channel provider"*"is not available"* ]]; then
        pass "channel setup error identifies the designed rejection"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "channel setup error does not contain a known rejection message"
        TESTS_FAILED=$((TESTS_FAILED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    api_get "/channels/bindings"
    require_status "user can still inspect configured channel bindings" "200" || return
    local items_is_array
    items_is_array=$(printf '%s' "$RESPONSE" | python3 -c 'import json,sys; print("1" if isinstance(json.load(sys.stdin).get("items"), list) else "0")' 2>/dev/null || echo 0)
    assert_eq "channel binding list exposes an items array" "$items_is_array" "1"

    local encoded_bot_id
    encoded_bot_id=$(urlencode "$BOT_CEO_UUID")
    api_get "/channels/bindings/by-target?target_type=bot&target_id=${encoded_bot_id}&channel_type=e2e-uninstalled-channel"
    require_status "user can inspect bindings for one bot target" "200" || return
    assert_json_eq "target-scoped channel binding list remains empty" "$RESPONSE" "items" "[]"

    local missing_binding="missing-binding-$$"
    api_patch "/channels/bindings/${missing_binding}" '{"active":false}'
    require_status "disabled bridge accepts a no-op pause" "200" || return
    assert_json_eq "disabled bridge pause is acknowledged" "$RESPONSE" "ok" "true"

    api_delete "/channels/bindings/${missing_binding}"
    require_status "disabled bridge accepts a no-op delete" "200" || return
    assert_json_eq "disabled bridge delete is acknowledged" "$RESPONSE" "ok" "true"

    api_get "/channels/bindings"
    require_status "disabled bridge remains free of phantom bindings" "200" || return
    assert_json_eq "disabled bridge binding list remains empty" "$RESPONSE" "items" "[]"
}

# User story: An operator inspects and coordinates the agent network through bcs-cli.
#
# Flow:
#   Check health -> list, get, and discover agents -> change and restore visibility
#   -> reconnect and generate onboarding information -> update status -> create a group
#   -> start a direct chat -> inspect groups and trusted relationships.
#
# Critical assertions:
#   - Directory commands return the exact seeded agents and requested identities.
#   - Visibility changes are read back and restored to the original value.
#   - Onboarding, group creation, and chat commands return actionable URLs or handles.
#   - Group-list output has a consistent count/entry shape and friends include the expected agent.
story_operator_coordinates_with_cli() {
    info "Story: an operator uses bcs-cli to inspect and coordinate the agent network"
    test_cli_health
    test_cli_list
    test_cli_get
    test_cli_discover
    test_cli_visibility_get_set
    test_cli_connect
    test_cli_onboard
    _story_cli_direct_onboard || return
    test_cli_update_status
    test_group_create_via_cli
    test_cli_chat
    test_cli_list_groups
    test_cli_friend
}
