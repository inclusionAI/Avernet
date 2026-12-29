#!/bin/bash
# Case-owned Bots. All mutations happen in the runner, never in $(...) or pipes.
# Parallel indexed arrays (Bash 3.2): UUID:attempted:case and current mock owner.
_bot_pending=()
# Never infer ownership by listing a resident driver's groups.
_group_pending=()
_bot_cleanup_users=()
# Each CLI session depends on two fixture IDs: uuid_a:uuid_b:directory.
_bot_session_dirs=()
_bot_case=''
_bot_signal=0
_bot_mutating=false

_bot_signal_exit() {
    # Record the new UUID or changed owner before running EXIT cleanup.
    if $_bot_mutating; then _bot_signal=$1; else exit "$1"; fi
}

_bot_finish_mutation() {
    _bot_mutating=false
    if [[ $_bot_signal != 0 ]]; then exit "$_bot_signal"; fi
}

_bot_exit() {
    local rc=$1
    trap - EXIT
    trap '' INT TERM
    bot_fixture_end || { [[ $rc != 0 ]] || rc=1; }
    _cleanup_response_files
    exit "$rc"
}

bot_fixture_install_traps() {
    trap '_bot_exit $?' EXIT
    trap '_bot_signal_exit 130' INT
    trap '_bot_signal_exit 143' TERM
}

bot_fixture_begin() {
    set +x
    _bot_case=$1
    BOT_FIXTURE_UUID=''
    BOT_FIXTURE_TOKEN=''
}

_bot_resident() {
    local var
    for var in "${_bot_resident_vars[@]}"; do
        [[ $1 == "${!var}" ]] && return 0
    done
    return 1
}

# Only accept string fields. Read sensitive JSON on stdin, not via argv.
_bot_field() {
    printf '%s' "$RESPONSE" | python3 -c '
import json, sys
try:
    value = json.load(sys.stdin).get(sys.argv[1])
    if isinstance(value, str):
        print(value)
except (ValueError, AttributeError):
    pass
' "$1"
}

bot_fixture_check_token() {
    set +x
    api_get /register/token
    assert_status 'obtain registration token' 200
    [[ $HTTP_STATUS == 200 ]] || return 1
    local valid=0
    printf '%s' "$RESPONSE" | python3 -c '
import json, sys
try:
    obj = json.load(sys.stdin)
    sys.exit(not (isinstance(obj.get("token"), str) and obj["token"] and obj.get("expires_at")))
except (ValueError, AttributeError):
    sys.exit(1)
' || valid=1
    assert_ok 'registration token and expiry are present' test "$valid" = 0
    return "$valid"
}

_bot_can_create() {
    local var
    [[ $BASH_SUBSHELL == 0 && -n $_bot_case ]] || return 1
    for var in "${_bot_resident_vars[@]}"; do
        [[ -n ${!var:-} ]] || return 1
    done
}

_bot_is_pending() {
    local entry
    for entry in ${_bot_pending[@]+"${_bot_pending[@]}"}; do
        [[ ${entry%%:*} == "$1" ]] && return 0
    done
    return 1
}

_bot_track_created() {
    local uuid=$1 owner=$2
    if _bot_is_pending "$uuid"; then
        assert_ok 'reject duplicate fixture UUID' false
        return 1
    fi
    _bot_pending+=("$uuid:0:$_bot_case")
    _bot_cleanup_users+=("$owner")
    info "ephemeral Bot case=$_bot_case uuid=$uuid"
}

_bot_register() {
    local query=$1 uuid
    api_post "/register?$query"
    assert_status 'register ephemeral Bot' 200
    # Still own the new identity on an unexpected successful status (e.g. 201).
    [[ $HTTP_STATUS == 2[0-9][0-9] ]] || return 1
    uuid=$(_bot_field bot_uuid)
    # BCS runtime tokens are plain UUIDs, not bot_<8 hex> identifiers.
    if [[ ! $uuid =~ ^bot_[0-9a-f]{8}$ ]] || _bot_resident "$uuid"; then
        assert_ok 'reject missing, unsafe or resident fixture UUID' false
        return 1
    fi
    _bot_track_created "$uuid" "$BCS_MOCK_USER_ID" || return 1
    [[ $HTTP_STATUS == 200 ]] || return 1
    BOT_FIXTURE_UUID=$uuid
    BOT_FIXTURE_TOKEN="$(_bot_field bot_token)"
    assert_ok 'registration returns a Bot token' test -n "$BOT_FIXTURE_TOKEN"
    [[ -n $BOT_FIXTURE_TOKEN ]]
}

bot_fixture_create() {
    set +x
    local query rc=0 _API_TIMEOUT=20
    BOT_FIXTURE_UUID='' BOT_FIXTURE_TOKEN=''
    _bot_can_create || return 1
    bot_fixture_check_token || return 1
    query=$(printf '%s' "$RESPONSE" | python3 -c '
import json, sys, urllib.parse
mint = json.load(sys.stdin)["token"]
print(urllib.parse.urlencode({"token": mint, "bot-name": sys.argv[1]}))
' "$1") || return 1
    _bot_mutating=true
    _bot_register "$query" || rc=1
    _bot_finish_mutation
    return "$rc"
}

_bot_ensure() {
    local uuid=$1 owner=$2 visibility=$3 created_rc=0
    api_request_headers POST "/admin/bots/$uuid/ensure" \
        "{\"staff_no\":\"$owner\",\"visibility\":\"$visibility\"}" "X-BCS-Service-Key: e2e-test-key" || HTTP_STATUS=000
    assert_status "ensure temporary Bot uuid=$uuid" 200
    [[ $HTTP_STATUS == 200 ]] || return 1
    # A pre-existing Bot is never ours. Require a JSON boolean, not "true".
    printf '%s' "$RESPONSE" | python3 -c '
import json, sys
try:
    result = json.load(sys.stdin)
    sys.exit(not (result.get("created") is True and result.get("bot_uuid", sys.argv[1]) == sys.argv[1]))
except (ValueError, AttributeError):
    sys.exit(1)
' "$uuid" || created_rc=1
    assert_ok "temporary Bot was newly created uuid=$uuid" test "$created_rc" = 0
    [[ $created_rc == 0 ]] || return 1
    _bot_track_created "$uuid" "$owner" || return 1
}

# Only the permission story's fresh, caller-generated IDs may use ensure.
# Defer INT/TERM through the response check AND the owner queue update.
bot_fixture_ensure() {
    set +x
    local uuid=$1 owner=$2 visibility=$3 rc=0 _API_TIMEOUT=20
    _bot_can_create || return 1
    [[ $uuid =~ ^e2e-(requester|private)-[0-9a-f]{32}$ && $owner =~ ^[0-9]+$ ]] || return 1
    [[ $visibility == protected || $visibility == private ]] || return 1
    if _bot_resident "$uuid" || _bot_is_pending "$uuid"; then return 1; fi
    _bot_mutating=true
    _bot_ensure "$uuid" "$owner" "$visibility" || rc=1
    _bot_finish_mutation
    return "$rc"
}

# Run a transfer/sync request only for a live fixture in this case. The caller
# still checks HTTP status and response; a rejected request keeps the old owner.
bot_fixture_change_owner() {
    set +x
    local uuid=$1 new_owner=$2 i rc=0
    shift 2
    [[ $BASH_SUBSHELL == 0 && -n $_bot_case && -n $new_owner && $# -gt 0 ]] || return 1
    _bot_resident "$uuid" && return 1
    (( ${#_bot_pending[@]} > 0 )) || return 1
    for i in "${!_bot_pending[@]}"; do
        [[ ${_bot_pending[$i]} == "$uuid:0:$_bot_case" ]] || continue
        _bot_mutating=true
        "$@" || rc=$?
        if [[ $rc == 0 && $HTTP_STATUS == 200 ]]; then
            _bot_cleanup_users[$i]=$new_owner
        fi
        _bot_finish_mutation
        return "$rc"
    done
    return 1
}

bot_fixture_delete() {
    set +x
    local uuid=$1 i entry attempted case_name status _API_TIMEOUT=15
    [[ $BASH_SUBSHELL == 0 ]] && ! _bot_resident "$uuid" || return 1
    (( ${#_bot_pending[@]} > 0 )) || return 1
    for i in "${!_bot_pending[@]}"; do
        entry=${_bot_pending[$i]}
        [[ ${entry%%:*} == "$uuid" ]] || continue
        entry=${entry#*:}; attempted=${entry%%:*}; case_name=${entry#*:}
        _bot_pending[$i]="$uuid:1:$case_name"
        local BCS_MOCK_USER_ID="${_bot_cleanup_users[$i]}"
        api_delete "/bots/$uuid"
        status=$HTTP_STATUS
        if [[ $status == 200 || ( $attempted == 1 && $status == 404 ) ]]; then
            api_get "/bots/$uuid"
            if [[ $HTTP_STATUS == 404 ]]; then
                unset '_bot_pending[i]' '_bot_cleanup_users[i]'
                assert_ok "removed ephemeral Bot case=$case_name uuid=$uuid (GET 404)" true
                return 0
            fi
            status="$status GET=$HTTP_STATUS"
        fi
        assert_ok "cleanup failed case=$case_name uuid=$uuid DELETE=$status" false
        return 1
    done
    return 1 # Never send a request for an unowned UUID.
}

# Allocate and track before the CLI can write credentials. Only ever retain
# paths created here, never directories supplied by a caller.
bot_fixture_session_dir() {
    local root=${TMPDIR:-/tmp} rc=1
    [[ $BASH_SUBSHELL == 0 && -n $_bot_case && $1 != "$2" ]] || return 1
    _bot_is_pending "$1" && _bot_is_pending "$2" || return 1
    [[ $root == /* ]] || root="$PWD/$root"
    _bot_mutating=true
    if BOT_FIXTURE_SESSION_DIR=$(mktemp -d "$root/bcs-cli.XXXXXXXX") && [[ -d $BOT_FIXTURE_SESSION_DIR ]]; then
        _bot_session_dirs+=("$1:$2:$BOT_FIXTURE_SESSION_DIR")
        rc=0
    fi
    _bot_finish_mutation
    return "$rc"
}

bot_fixture_cleanup_sessions() {
    local i entry first second dir rc=0
    [[ $BASH_SUBSHELL == 0 ]] || return 1
    (( ${#_bot_session_dirs[@]} > 0 )) || return 0
    for i in "${!_bot_session_dirs[@]}"; do
        entry=${_bot_session_dirs[$i]}
        first=${entry%%:*}
        entry=${entry#*:}
        second=${entry%%:*}
        dir=${entry#*:}
        if _bot_is_pending "$first" || _bot_is_pending "$second"; then
            warn "Retaining CLI session directory $dir until fixture deletion is confirmed"
            continue
        fi
        if rm -rf -- "$dir"; then
            unset '_bot_session_dirs[i]'
        else
            assert_ok "cleanup failed for CLI session directory $dir" false
            rc=1
        fi
    done
    return "$rc"
}

group_fixture_track() {
    if [[ $BASH_SUBSHELL != 0 || ! $1 =~ ^[a-zA-Z0-9_-]+$ || ! $2 =~ ^[a-zA-Z0-9_-]+$ ]]; then
        assert_ok 'cannot track group creation' false
        return 1
    fi
    _group_pending+=("$1:$2")
}

group_fixture_cleanup() {
    local i id driver status attempt cleaned rc=0 _API_TIMEOUT=20
    local retry_delay="${GROUP_FIXTURE_CLEANUP_RETRY_DELAY:-1}"
    (( ${#_group_pending[@]} > 0 )) || return 0
    for i in "${!_group_pending[@]}"; do
        id=${_group_pending[$i]%%:*}
        driver=${_group_pending[$i]#*:}
        cleaned=false
        status=''
        for attempt in 1 2 3; do
            api_delete "/groups/$id?bot_id=$driver"
            status=$HTTP_STATUS
            if [[ $status == 200 || $status == 404 ]]; then
                api_get "/groups/$id"
                if [[ $HTTP_STATUS == 404 ]]; then
                    cleaned=true
                    break
                fi
                status="$status GET=$HTTP_STATUS"
            fi
            [[ $attempt -lt 3 ]] && sleep "$retry_delay"
        done
        if [[ $cleaned == true ]]; then
            unset '_group_pending[i]'
            continue
        fi
        assert_ok "group cleanup failed id=$id DELETE=$status" false
        rc=1
    done
    return "$rc"
}

bot_fixture_end() {
    set +x
    local entry rc=0
    [[ $BASH_SUBSHELL == 0 ]] || return 1
    group_fixture_cleanup || rc=1
    BOT_FIXTURE_TOKEN='' BOT_FIXTURE_UUID='' _bot_case=''
    for entry in ${_bot_pending[@]+"${_bot_pending[@]}"}; do
        bot_fixture_delete "${entry%%:*}" || rc=1
    done
    bot_fixture_cleanup_sessions || rc=1
    _clear_response
    return "$rc"
}

bot_fixture_check_residents() {
    local var uuid rc=0
    for var in "${_bot_resident_vars[@]}"; do
        uuid=${!var}
        api_get "/bots/$uuid"
        if [[ $HTTP_STATUS == 200 && $(_bot_field bot_uuid) == "$uuid" ]]; then
            assert_ok "resident identity unchanged uuid=$uuid" true
        else
            assert_ok "resident identity changed or unavailable uuid=$uuid" false
            rc=1
        fi
    done
    return "$rc"
}
