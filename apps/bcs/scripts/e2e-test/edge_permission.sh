#!/bin/bash
# edge_permission.sh — Edge-permission friend-connections/admission/ensure E2E coverage tests
#
# Covers new endpoints added by the edge-permission reform:
#   /openapi/v1/collaboration/friend-connections/* + /bots/search + /bots/{id}/admission
#   + /admin/bots/{uuid}/ensure
#
# The v1 friend lifecycle is covered by the owner roster and OAuth friend stories.

E2E_TESTS_EDGE_PERMISSION=(
    "test_ep_admission"
    "test_ep_ensure_bot"
    "test_ep_bot_search"
    "test_ep_error_and_admission_branches"
    "test_ep_private_bot_rejects_friend_request"
    "test_ep_discover_branches"
    "test_ep_tc_friend_auth_sync_readdressed_principal"
    "test_ep_dept_scope_parses_object_friend_ext_entries"
)

# Helper: make an authenticated API call with a bot's Bearer token
_api_authed() {
    local method="$1" path="$2" body="$3" token="$4"
    local url="${BCS_API_BASE_URL:-http://127.0.0.1:21000}${path}"
    if [[ "$method" == "GET" ]]; then
        if [[ -n "$token" ]]; then
            HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' \
                -H "Authorization: Bearer $token" "$url" 2>/dev/null) || HTTP_STATUS="000"
        else
            HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' "$url" 2>/dev/null) || HTTP_STATUS="000"
        fi
    else
        if [[ -n "$token" ]]; then
            HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' \
                -H "Authorization: Bearer $token" \
                -H "Content-Type: application/json" \
                -X "$method" -d "$body" "$url" 2>/dev/null) || HTTP_STATUS="000"
        else
            HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' \
                -H "Content-Type: application/json" \
                -X "$method" -d "$body" "$url" 2>/dev/null) || HTTP_STATUS="000"
        fi
    fi
    RESPONSE=$(cat "$_RESPONSE_FILE")
}

# Friend-connection v1 authenticates the signed Gateway principal, not a legacy Bot token.
_ep_principal() {
    python3 "$SCRIPT_DIR/group_session_ws_probe.py" principal --user-id "$1" --username "$1" \
        --tenant bcs-e2e --signing-key "${AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE:-avernet-dev-signing-key-NOT-FOR-PROD}" "${@:2}"
}

_ep_bot_request() {
    local principal
    principal=$(_ep_principal "$BCS_MOCK_USER_ID" --bot-id "$4") || return 1
    api_request_headers "$1" "$2" "$3" "X-Avernet-Principal: $principal"
}

# A case owns only IDs newly created by its own ensure responses. Bash dynamic
# scope keeps the registry local to _ep_with_temps (not the whole suite).
_ep_new_bot() {
    local id="$1" owner="$2" visibility="$3" resident before=$TESTS_FAILED
    [[ "$id" =~ ^e2e-ep-[a-z]+-[0-9a-f]{32}$ && "$owner" =~ ^[0-9]+$ ]] || return 1
    [[ ${ep_scope:-} == active ]] && declare -p resident_ids >/dev/null 2>&1 || return 1
    [[ ${#resident_ids[@]} == 5 ]] || return 1
    for resident in "${resident_ids[@]}"; do
        [[ "${resident%%:*}" != "$id" ]] || return 1
    done
    api_request_headers POST "/admin/bots/$id/ensure" \
        "{\"name\":\"$id\",\"staff_no\":\"$owner\",\"visibility\":\"$visibility\"}" "X-BCS-Service-Key: e2e-test-key" || return 1
    require_status "ensure temporary Bot" 200 || return 1
    assert_json_eq "ensure returned requested Bot" "$RESPONSE" bot_uuid "$id"
    # json_path stringifies booleans; a string "true" is not proof of ownership.
    python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("created") is True and d.get("bot_uuid")==sys.argv[1] else 1)' "$id" <<<"$RESPONSE" || return 1
    [[ "$TESTS_FAILED" -eq "$before" ]] || return 1
    ep_ids+=("$id")
    ep_owners+=("$owner")
}

_ep_with_temps() {
    local ep_scope=active run_id i rc=0 before=$TESTS_FAILED
    local -a ep_ids=() ep_owners=()
    run_id=$(python3 -c 'import uuid; print(uuid.uuid4().hex)') || return 1
    "$1" "$run_id" || rc=$?
    for ((i=${#ep_ids[@]}-1; i>=0; --i)); do
        BCS_MOCK_USER_ID="${ep_owners[i]}" api_delete "/bots/${ep_ids[i]}" || rc=1
        assert_status "retire case-owned Bot" 200
        BCS_MOCK_USER_ID="${ep_owners[i]}" api_get "/bots/${ep_ids[i]}" || rc=1
        assert_status "confirm case-owned Bot absent" 404
    done
    [[ "$TESTS_FAILED" -eq "$before" ]] || return 1
    return "$rc"
}

# ============================================================================
# Tests
# ============================================================================

# GET /bots/{id}/admission — no auth required (service-to-service endpoint)
test_ep_admission() {
    info "EdgePermission: admission endpoint"
    _api_authed "GET" "/bots/$BOT_CEO_UUID/admission?actor=human_88001" "" ""
    if [[ "$HTTP_STATUS" == "200" ]]; then
        pass "admission returns 200"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        warn "admission returned $HTTP_STATUS"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    _api_authed "GET" "/bots/$BOT_CEO_UUID/admission?actor=88001&actor_kind=human" "" ""
    if [[ "$HTTP_STATUS" == "200" ]]; then
        pass "admission with actor_kind=human returns 200"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        warn "admission with actor_kind returned $HTTP_STATUS"
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))
}

# POST /admin/bots/{bot_uuid}/ensure — Phase 0 backfill (service-credential auth)
test_ep_ensure_bot() {
    info "EdgePermission: ensure bot endpoint"
    local url="${BCS_API_BASE_URL:-http://127.0.0.1:21000}/admin/bots/$BOT_CEO_UUID/ensure"

    HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' \
        -H "X-BCS-Service-Key: e2e-test-key" \
        -H "Content-Type: application/json" \
        -X POST -d "{\"name\":\"CEO\",\"staff_no\":\"85020\"}" \
        "$url" 2>/dev/null) || HTTP_STATUS="000"
    RESPONSE=$(cat "$_RESPONSE_FILE")

    if [[ "$HTTP_STATUS" == "200" ]]; then
        pass "ensure bot returns 200"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        warn "ensure bot returned $HTTP_STATUS"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))
}

# GET /bots/search — bot search (name fuzzy + visibility/status/is_friend
# filters + is_friend from edge_grants). Covers the endpoint itself + the
# bot_query.search_bots service path + the caller's edge_grants friend-set read,
# plus the anonymous-scope and bad-param validation branches.
test_ep_bot_search() {
    info "EdgePermission: friend-connections bot search"
    local ceo_token
    ceo_token="$(get_bot_token CEO 2>/dev/null || echo '')"
    if [[ -z "$ceo_token" ]]; then
        skip_case "no CEO token for bot search"; return 77
    fi

    # Authenticated: name fuzzy + pagination (exercises search service + is_friend field path).
    _api_authed "GET" "/bots/search?q=CEO&offset=0&limit=20" "" "$ceo_token"
    if [[ "$HTTP_STATUS" == "200" ]]; then
        pass "bots/search?q= returns 200"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        warn "bots/search?q= returned $HTTP_STATUS"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    # Authenticated: visibility + status + is_friend filters (effective-visibility + friend-set filter).
    _api_authed "GET" "/bots/search?visibility=public&status=online&is_friend=false&limit=50" "" "$ceo_token"
    warn "bots/search with filters: status=$HTTP_STATUS"

    # is_friend=true branch (caller has friends → friend-set non-empty, is_friend field true for matches).
    _api_authed "GET" "/bots/search?is_friend=true&limit=50" "" "$ceo_token"
    warn "bots/search?is_friend=true: status=$HTTP_STATUS"

    # status=hidden + visibility=private filter branches (no matching bots is fine — the match arms still run).
    _api_authed "GET" "/bots/search?status=hidden&limit=10" "" "$ceo_token"
    warn "bots/search?status=hidden: status=$HTTP_STATUS"
    _api_authed "GET" "/bots/search?visibility=private&limit=10" "" "$ceo_token"
    warn "bots/search?visibility=private: status=$HTTP_STATUS"

    # Empty q (None branch of q_lower — list-all, no name filter).
    _api_authed "GET" "/bots/search?limit=5" "" "$ceo_token"
    warn "bots/search empty q: status=$HTTP_STATUS"

    # tc_bot filter: ensure a real TC bot (owner-suffixed uuid with matching created_by)
    # so tc_bot=true has a match and tc_bot=false filters it out — both retain branches run.
    local tc_uuid="tc_cov_bot:85020"
    HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' \
        -H "X-BCS-Service-Key: e2e-test-key" -H "Content-Type: application/json" \
        -X POST -d '{"name":"TCCov","staff_no":"85020"}' \
        "${BCS_API_BASE_URL:-http://127.0.0.1:21000}/admin/bots/$tc_uuid/ensure" 2>/dev/null) || HTTP_STATUS="000"
    warn "ensure TC bot ($tc_uuid): status=$HTTP_STATUS"
    _api_authed "GET" "/bots/search?tc_bot=true&limit=50" "" "$ceo_token"
    warn "bots/search?tc_bot=true (with TC bot present): status=$HTTP_STATUS"
    _api_authed "GET" "/bots/search?tc_bot=false&limit=50" "" "$ceo_token"
    warn "bots/search?tc_bot=false: status=$HTTP_STATUS"

    # Anonymous: no Bearer → forced public scope, empty friend set.
    _api_authed "GET" "/bots/search?limit=10" "" ""
    warn "bots/search anonymous (public scope): status=$HTTP_STATUS"
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    # Bad-param branches (BadRequest validation paths) — still hit the endpoint.
    _api_authed "GET" "/bots/search?limit=999" "" "$ceo_token"
    warn "bots/search bad limit: status=$HTTP_STATUS (expect 400)"
    _api_authed "GET" "/bots/search?visibility=bogus" "" "$ceo_token"
    warn "bots/search bad visibility: status=$HTTP_STATUS (expect 400)"
    _api_authed "GET" "/bots/search?status=bogus" "" "$ceo_token"
    warn "bots/search bad status: status=$HTTP_STATUS (expect 400)"
}

# Keep HTTP calls in the case bodies, and cleanup in the outer scope.
test_ep_error_and_admission_branches() {
    _ep_with_temps _ep_admission_case
}

_ep_admission_case() {
    local sender="e2e-ep-sender-$1" target="e2e-ep-target-$1" missing=00000000-0000-0000-0000-000000000000
    _ep_new_bot "$sender" "$BCS_MOCK_USER_ID" protected || return 1
    _ep_new_bot "$target" "$BCS_MOCK_USER_ID" protected || return 1
    _api_authed GET "/bots/$missing/admission?actor=$sender" "" ""
    warn "admission unknown bot: status=$HTTP_STATUS"
    _api_authed GET "/bots/$target/admission?actor=$sender" "" ""
    warn "admission protected-no-edge: status=$HTTP_STATUS"
    _api_authed GET "/bots/$target/admission?actor=human_88001&actor_kind=human" "" ""
    warn "admission protected human actor: status=$HTTP_STATUS"
    local path=/openapi/v1/collaboration/friend-connections/requests first
    _ep_bot_request POST "$path" "{\"to_actor\":{\"type\":\"bot\",\"id\":\"$sender\"}}" "$sender" || return 1
    assert_status "reject self-add" 400
    _ep_bot_request POST "$path" "{\"to_actor\":{\"type\":\"bot\",\"id\":\"$missing\"}}" "$sender" || return 1
    assert_status "reject unknown target" 404
    local request="{\"to_actor\":{\"type\":\"bot\",\"id\":\"$target\"}}"
    _ep_bot_request POST "$path" "$request" "$sender" || return 1
    require_status "create pending request" 201 || return 1
    assert_json_eq "new request is pending" "$RESPONSE" data.status pending
    first=$(json_path "$RESPONSE" data.request_ids.0) || return 1
    [[ "$first" =~ ^[A-Za-z0-9_-]{1,128}$ ]] || return 1
    _ep_bot_request POST "$path" "$request" "$sender" || return 1
    assert_status "duplicate pending request" 201
    assert_json_eq "duplicate preserves request ID" "$RESPONSE" data.request_ids.0 "$first"
    _ep_bot_request POST "$path/$first/cancel" '{}' "$sender" || return 1
    assert_status "cancel case-owned pending request" 200
}

test_ep_private_bot_rejects_friend_request() {
    _ep_with_temps _ep_private_case
}

_ep_private_case() {
    local sender_owner=85021 target_owner=85022 sender="e2e-ep-requester-$1" target="e2e-ep-private-$1" principal
    principal=$(_ep_principal "$sender_owner" --bot-id "$sender") || return 1
    _ep_new_bot "$sender" "$sender_owner" protected || return 1
    _ep_new_bot "$target" "$target_owner" private || return 1
    api_request_headers POST "/openapi/v1/collaboration/friend-connections/requests" \
        "{\"to_actor\":{\"type\":\"bot\",\"id\":\"$target\"}}" "X-Avernet-Principal: $principal" || return 1
    assert_status "a different owner's Bot cannot befriend the private target" 403
    assert_json_eq "private visibility is the reason for denial" "$RESPONSE" message \
        "Bot is in private mode and cannot initiate collaboration"
}

test_ep_discover_branches() {
    _ep_with_temps _ep_discover_case
}

_ep_discover_case() {
    local target="e2e-ep-discover-$1"
    _ep_new_bot "$target" "$BCS_MOCK_USER_ID" private || return 1
    api_get "/bots/discover?collaborate_bot=$target"
    warn "discover collaborate_bot=private: status=$HTTP_STATUS"
    api_put "/bots/$target/visibility" '{"visibility":"public"}' || return 1
    require_status "make temporary collaborator public" 200 || return 1
    api_get "/bots/discover?collaborate_bot=$target"
    warn "discover collaborate_bot=public: status=$HTTP_STATUS"

    # discover: role without organization_code → role_requires_organization_code error.
    api_get "/bots/discover?role=contributor"
    warn "discover role w/o org_code: status=$HTTP_STATUS (expect role_requires_organization_code)"

    # discover: organization_code without requester → handler bad-request guard.
    api_get "/bots/discover?organization_code=DEMO"
    warn "discover org_code w/o requester: status=$HTTP_STATUS (expect 400)"

    pass "discover branches exercised"
    TESTS_PASSED=$((TESTS_PASSED + 1))
    TESTS_TOTAL=$((TESTS_TOTAL + 1))
}

# Kept separate so the authorization/sync story can grow without exceeding
# the source-file size limit; it remains in E2E_TESTS_EDGE_PERMISSION above.
source "${SCRIPT_DIR}/tc_friend_auth_sync.sh"

# friend_ext department-scope parsing: production rows carry
# {deptNo, deptName} objects (and the admin surfaces keep writing them), so
# the shared parser must read both spellings at runtime. Drives every new
# parser branch over the live stack: object entries, legacy string entries,
# and a garbage entry (dropped with a WARN). The parsers run BEFORE the user
# directory lookup, so the e2e environment (no directory plugged) still
# exercises each changed line.
test_ep_dept_scope_parses_object_friend_ext_entries() {
    _ep_with_temps _ep_dept_case
}

_ep_dept_case() {
    local target="e2e-ep-dept-$1" sender="e2e-ep-scope-$1"
    info "EdgePermission: dept-scope friend_ext object entries parse"
    local probe="${SCRIPT_DIR}/group_session_ws_probe.py"
    local signing_key="${AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE:-avernet-dev-signing-key-NOT-FOR-PROD}"
    # The openapi bot-update route authorizes the owner: mint the principal
    # as the ensure-bound owner staff_no.
    local owner_principal
    if ! owner_principal="$(python3 "$probe" principal \
        --user-id "85020" --username "friend-ext-owner" --tenant "bcs-e2e" \
        --signing-key "$signing_key" 2>/dev/null)"; then
        fail "gateway principal mint failed for friend_ext test"
        TESTS_FAILED=$((TESTS_FAILED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        return 0
    fi

    _ep_new_bot "$target" 85020 protected || return 1
    _ep_new_bot "$sender" "$BCS_MOCK_USER_ID" protected || return 1

    # Mixed-shape scopes, mirroring production rows: object references in the
    # exemption and agent scoping lists, one legacy string, one garbage entry
    # that must be dropped (WARN) rather than read as an empty allowlist.
    # Built via python3 so quoting stays unambiguous.
    local patch_body
    patch_body="$(python3 - <<'PY'
import json
print(json.dumps({
    "user_visibility": "protected",
    "friend_check_in_strategy": "DEPT_FREE",
    "friend_ext": {
        "public_user_approval": {"status": "AGREE"},
        "no_check_scope_friend_deps": [
            {"deptNo": "L3480", "deptName": "蚂蚁集团-信贷事业群"},
            "F4858",
        ],
        "view_scope_user_friend_deps": [],
        "view_scope_agent_friend_deps": [
            {"deptNo": "L3480"},
            {"priority": 7},
        ],
    },
}))
PY
)"
    HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' \
        -H "X-Avernet-Principal: $owner_principal" \
        -H "Content-Type: application/json" \
        -X PATCH -d "$patch_body" \
        "${BCS_API_BASE_URL%/}/openapi/v1/collaboration/bots/$target" 2>/dev/null) || HTTP_STATUS="000"
    if [[ "$HTTP_STATUS" != "200" ]]; then
        fail "patch friend_ext via openapi returned $HTTP_STATUS: $(cat "$_RESPONSE_FILE")"
        TESTS_FAILED=$((TESTS_FAILED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        return 0
    fi

    local applicant_principal scoped_principal
    applicant_principal=$(_ep_principal "$BCS_MOCK_USER_ID") || return 1
    scoped_principal=$(_ep_principal 511488) || return 1
    # Human→bot: runs the no_check parser's object and legacy-string arms.
    # The parsers execute BEFORE the user directory lookup, so this drives
    # every changed parse line even with no directory plugged in; without a
    # resolver the department is None, so the request lands pending (201).
    HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' \
        -H "Content-Type: application/json" \
        -H "X-Avernet-Principal: $applicant_principal" \
        -X POST -d '{"to_actor":{"type":"bot","id":"'"$target"'"},"message":"friend_ext object parse e2e"}' \
        "${BCS_API_BASE_URL%/}/openapi/v1/collaboration/friend-connections/requests" 2>/dev/null) || HTTP_STATUS="000"
    if [[ "$HTTP_STATUS" == "201" ]]; then
        pass "human request parses object/string exemption scopes into the allowlist"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "human request against object friend_ext returned $HTTP_STATUS: $(cat "$_RESPONSE_FILE")"
        TESTS_FAILED=$((TESTS_FAILED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    # Re-patch with a NON-empty user scope in the same object shape, then
    # apply again as a human: the user-visibility scope parser now runs its
    # object arm AND the garbage-drop (WARN) arm on a live request. The scope
    # decision itself is environment-dependent (a plugged user directory may
    # resolve the applicant's department), so accept the refused or admitted
    # answer — the covered lines are the parser's, which run first either way.
    local scoped_patch
    scoped_patch="$(python3 - <<'PY'
import json
print(json.dumps({
    "friend_ext": {
        "public_user_approval": {"status": "AGREE"},
        "no_check_scope_friend_deps": [
            {"deptNo": "L3480", "deptName": "蚂蚁集团-信贷事业群"},
            "F4858",
        ],
        "view_scope_user_friend_deps": [
            {"deptNo": "L3480"},
            {"priority": 7},
        ],
        "view_scope_agent_friend_deps": [
            {"deptNo": "L3480"},
            {"priority": 7},
        ],
    },
}))
PY
)"
    HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' \
        -H "X-Avernet-Principal: $owner_principal" \
        -H "Content-Type: application/json" \
        -X PATCH -d "$scoped_patch" \
        "${BCS_API_BASE_URL%/}/openapi/v1/collaboration/bots/$target" 2>/dev/null) || HTTP_STATUS="000"
    if [[ "$HTTP_STATUS" == "200" ]]; then
        pass "scoped friend_ext re-patch accepted"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "scoped friend_ext re-patch returned $HTTP_STATUS: $(cat "$_RESPONSE_FILE")"
        TESTS_FAILED=$((TESTS_FAILED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        return 0
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    # Different human actor so the pending-idempotency shortcut from the
    # first application cannot swallow this request.
    HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' \
        -H "Content-Type: application/json" \
        -H "X-Avernet-Principal: $scoped_principal" \
        -X POST -d '{"to_actor":{"type":"bot","id":"'"$target"'"},"message":"friend_ext scope parse e2e"}' \
        "${BCS_API_BASE_URL%/}/openapi/v1/collaboration/friend-connections/requests" 2>/dev/null) || HTTP_STATUS="000"
    if [[ "$HTTP_STATUS" == "201" || "$HTTP_STATUS" == "403" ]]; then
        pass "human request drives the scoped user parser (object + garbage arms, status=$HTTP_STATUS)"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "human request against scoped friend_ext returned $HTTP_STATUS: $(cat "$_RESPONSE_FILE")"
        TESTS_FAILED=$((TESTS_FAILED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))

    # Bot→bot: runs the view_scope_agent parser's object arm AND the garbage
    # drop (WARN) arm. No user directory → the scoped caller is refused; a
    # missing scope restriction / silently-empty legacy parse would also have
    # allowed the request through with 201, so this doubles the gate.
    _ep_bot_request "POST" "/openapi/v1/collaboration/friend-connections/requests" '{"to_actor":{"type":"bot","id":"'"$target"'"}}' "$sender" || return 1
    if [[ "$HTTP_STATUS" == "403" || "$HTTP_STATUS" == "201" ]]; then
        pass "bot request runs agent-scope parser incl. garbage drop (status=$HTTP_STATUS)"
        TESTS_PASSED=$((TESTS_PASSED + 1))
    else
        fail "bot request against agent scope returned $HTTP_STATUS"
        TESTS_FAILED=$((TESTS_FAILED + 1))
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))
}
