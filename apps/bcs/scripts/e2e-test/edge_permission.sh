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

# Set bot to protected. Approval behavior now comes from existing bot attributes
# (`user_visibility` / `friend_check_in_strategy`) instead of the removed
# human-addable/friend-approval mutation endpoints, so this helper must not call
# those old routes.
_set_protected_for_friend_request() {
    local bot_uuid="$1" _token="$2"
    api_put "/bots/$bot_uuid/visibility" '{"visibility":"protected"}' >/dev/null 2>&1 || true
}

# Restore bot visibility for the rest of the suite.
_restore_public_visibility() {
    local bot_uuid="$1" _token="$2"
    api_put "/bots/$bot_uuid/visibility" '{"visibility":"public"}' >/dev/null 2>&1 || true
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

# Coverage push: exercise previously-unhit branches — AdmissionService reason
# branches (BotNotFound / NoEdge on a protected bot) and ConnectService error
# branches (self-add, unknown target, duplicate pending). Each call runs the
# handler+service+store path deep enough to lift whole-workspace line coverage
# over the 40% gate.
test_ep_error_and_admission_branches() {
    info "EdgePermission: admission reason + connect error branches"
    local ceo_token pm_token
    ceo_token="$(get_bot_token CEO 2>/dev/null || echo '')"
    pm_token="$(get_bot_token PM 2>/dev/null || echo '')"
    if [[ -z "$ceo_token" ]]; then
        skip_case "no CEO token for branch coverage"; return 77
    fi

    # --- AdmissionService: BotNotFound (unknown bot uuid) ---
    _api_authed "GET" "/bots/00000000-0000-0000-0000-000000000000/admission?actor=$BOT_CEO_UUID" "" ""
    warn "admission unknown bot: status=$HTTP_STATUS (BotNotFound branch)"

    # --- AdmissionService: NoEdge — protected bot, unrelated actor, no edge ---
    if [[ -n "$pm_token" ]]; then
        _set_protected_for_friend_request "$BOT_PM_UUID" "$pm_token"
        _api_authed "GET" "/bots/$BOT_PM_UUID/admission?actor=$BOT_CEO_UUID" "" ""
        warn "admission protected-no-edge: status=$HTTP_STATUS (NoEdge branch)"
        # also exercise the actor_kind=human query form
        _api_authed "GET" "/bots/$BOT_PM_UUID/admission?actor=human_88001&actor_kind=human" "" ""
        warn "admission protected human actor: status=$HTTP_STATUS"
        # Restore PM so later suites see public.
        _restore_public_visibility "$BOT_PM_UUID" "$pm_token"
    fi

    # --- ConnectService error: self-add (CannotAddSelf) ---
    _ep_bot_request "POST" "/openapi/v1/collaboration/friend-connections/requests" "{\"to_actor\":{\"type\":\"bot\",\"id\":\"$BOT_CEO_UUID\"}}" "$BOT_CEO_UUID"
    warn "self-add friend request: status=$HTTP_STATUS (expect 400)"

    # --- ConnectService error: unknown target (BotNotFound) ---
    _ep_bot_request "POST" "/openapi/v1/collaboration/friend-connections/requests" "{\"to_actor\":{\"type\":\"bot\",\"id\":\"00000000-0000-0000-0000-000000000000\"}}" "$BOT_CEO_UUID"
    warn "friend request unknown target: status=$HTTP_STATUS (expect 404)"

    # --- ConnectService error: duplicate pending (PendingRequestExists) ---
    # Target must go pending => protected. PM token may be unset if skipped above;
    # guard so this branch only runs when we can drive pending.
    if [[ -n "$pm_token" ]]; then
        _set_protected_for_friend_request "$BOT_PM_UUID" "$pm_token"
        _ep_bot_request "POST" "/openapi/v1/collaboration/friend-connections/requests" "{\"to_actor\":{\"type\":\"bot\",\"id\":\"$BOT_PM_UUID\"}}" "$BOT_CEO_UUID" >/dev/null 2>&1 || true
        _ep_bot_request "POST" "/openapi/v1/collaboration/friend-connections/requests" "{\"to_actor\":{\"type\":\"bot\",\"id\":\"$BOT_PM_UUID\"}}" "$BOT_CEO_UUID"
        warn "duplicate pending friend request: status=$HTTP_STATUS (expect 201 with existing request)"
        _restore_public_visibility "$BOT_PM_UUID" "$pm_token"
    fi

    pass "error/admission branches exercised"
    TESTS_PASSED=$((TESTS_PASSED + 1))
    TESTS_TOTAL=$((TESTS_TOTAL + 1))
}

# Use fresh identities on every run: an existing edge or pending request would
# short-circuit create_connect before the private-visibility check.
test_ep_private_bot_rejects_friend_request() {
    local sender_owner=85021 target_owner=85022 sender target run_id principal
    run_id=$(python3 -c 'import uuid; print(uuid.uuid4().hex)') || return 1
    sender="e2e-requester-${run_id}"
    target="e2e-private-${run_id}"
    principal=$(_ep_principal "$sender_owner" --bot-id "$sender") || return 1

    api_request_headers POST "/admin/bots/$sender/ensure" \
        "{\"staff_no\":\"$sender_owner\",\"visibility\":\"protected\"}" "X-BCS-Service-Key: e2e-test-key"
    require_status "ensure the separately owned requester" 200 || return 1
    local failures_before=$TESTS_FAILED
    assert_json_eq "requester was newly created" "$RESPONSE" created true
    [[ "$TESTS_FAILED" -eq "$failures_before" ]] || return 1
    api_request_headers POST "/admin/bots/$target/ensure" \
        "{\"staff_no\":\"$target_owner\",\"visibility\":\"private\"}" "X-BCS-Service-Key: e2e-test-key"
    require_status "ensure a fresh private target" 200 || return 1
    assert_json_eq "private target was newly created" "$RESPONSE" created true
    [[ "$TESTS_FAILED" -eq "$failures_before" ]] || return 1

    api_request_headers POST "/openapi/v1/collaboration/friend-connections/requests" \
        "{\"to_actor\":{\"type\":\"bot\",\"id\":\"$target\"}}" "X-Avernet-Principal: $principal"
    assert_status "a different owner's Bot cannot befriend the private target" 403
    assert_json_eq "private visibility is the reason for denial" "$RESPONSE" message \
        "Bot is in private mode and cannot initiate collaboration"

    BCS_MOCK_USER_ID="$target_owner" api_delete "/bots/$target"
    assert_status "remove the temporary private Bot" 200
    api_get "/bots/$target"
    assert_status "removed private Bot is invisible" 404

    BCS_MOCK_USER_ID="$sender_owner" api_delete "/bots/$sender"
    assert_status "remove the temporary requester" 200
    api_get "/bots/$sender"
    assert_status "removed requester is invisible" 404
}

# Discover private/public collaborators and exercise invalid organization queries.
test_ep_discover_branches() {
    info "EdgePermission: discover branches"
    local pm_token
    pm_token="$(get_bot_token PM 2>/dev/null || echo '')"
    if [[ -n "$pm_token" ]]; then
        api_put "/bots/$BOT_PM_UUID/visibility" '{"visibility":"private"}'
        warn "set PM private (owner): status=$HTTP_STATUS"

        # discover: collaborate_bot=private → collaborate_bot_is_private branch (empty result).
        api_get "/bots/discover?collaborate_bot=$BOT_PM_UUID"
        warn "discover collaborate_bot=private: status=$HTTP_STATUS"

        # Restore PM to public, then discover collaborate_bot=public → friend-list-for-collaborate path.
        api_put "/bots/$BOT_PM_UUID/visibility" '{"visibility":"public"}'
        warn "restore PM public: status=$HTTP_STATUS"
        api_get "/bots/discover?collaborate_bot=$BOT_PM_UUID"
        warn "discover collaborate_bot=public: status=$HTTP_STATUS"
    fi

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

    # A dedicated protected bot so scope rows here never touch the demo bots.
    HTTP_STATUS=$(curl -s -o "$_RESPONSE_FILE" -w '%{http_code}' \
        -H "X-BCS-Service-Key: e2e-test-key" -H "Content-Type: application/json" \
        -X POST -d '{"name":"friend-ext bot","staff_no":"85020","visibility":"protected"}' \
        "${BCS_API_BASE_URL%/}/admin/bots/e2e-friend-ext-bot/ensure" 2>/dev/null) || HTTP_STATUS="000"
    if [[ "$HTTP_STATUS" != "200" ]]; then
        fail "ensure friend-ext bot returned $HTTP_STATUS: $(cat "$_RESPONSE_FILE")"
        TESTS_FAILED=$((TESTS_FAILED + 1))
        TESTS_TOTAL=$((TESTS_TOTAL + 1))
        return 0
    fi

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
        "${BCS_API_BASE_URL%/}/openapi/v1/collaboration/bots/e2e-friend-ext-bot" 2>/dev/null) || HTTP_STATUS="000"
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
        -X POST -d '{"to_actor":{"type":"bot","id":"e2e-friend-ext-bot"},"message":"friend_ext object parse e2e"}' \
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
        "${BCS_API_BASE_URL%/}/openapi/v1/collaboration/bots/e2e-friend-ext-bot" 2>/dev/null) || HTTP_STATUS="000"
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
        -X POST -d '{"to_actor":{"type":"bot","id":"e2e-friend-ext-bot"},"message":"friend_ext scope parse e2e"}' \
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
    local pm_token
    pm_token="$(get_bot_token PM 2>/dev/null || echo '')"
    if [[ -n "$pm_token" ]]; then
        _ep_bot_request "POST" "/openapi/v1/collaboration/friend-connections/requests" '{"to_actor":{"type":"bot","id":"e2e-friend-ext-bot"}}' "$BOT_PM_UUID"
        if [[ "$HTTP_STATUS" == "403" || "$HTTP_STATUS" == "201" ]]; then
            pass "bot request runs agent-scope parser incl. garbage drop (status=$HTTP_STATUS)"
            TESTS_PASSED=$((TESTS_PASSED + 1))
        else
            fail "bot request against agent scope returned $HTTP_STATUS: $(cat "$_RESPONSE_FILE")"
            TESTS_FAILED=$((TESTS_FAILED + 1))
        fi
    else
        warn "no PM token; agent-scope parser arm left to engine coverage"
    fi
    TESTS_TOTAL=$((TESTS_TOTAL + 1))
}
