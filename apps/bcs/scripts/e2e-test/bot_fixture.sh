#!/bin/bash
# Case-owned Bots. All mutations happen in the runner, never in $(...) or pipes.
# Parallel indexed arrays (Bash 3.2): UUID:attempted:case and current mock owner.
_bot_pending=()
_bot_cleanup_users=()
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
    case "$1" in
        "$BOT_CEO_UUID"|"$BOT_PM_UUID"|"$BOT_ENG_UUID"|"$BOT_QA_UUID"|"$BOT_CS_UUID") return 0 ;;
        *) return 1 ;;
    esac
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

_bot_register() {
    local query=$1 uuid entry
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
    for entry in ${_bot_pending[@]+"${_bot_pending[@]}"}; do
        if [[ ${entry%%:*} == "$uuid" ]]; then
            assert_ok 'reject duplicate fixture UUID' false
            return 1
        fi
    done
    _bot_pending+=("$uuid:0:$_bot_case")
    _bot_cleanup_users+=("$BCS_MOCK_USER_ID")
    info "ephemeral Bot case=$_bot_case uuid=$uuid"
    [[ $HTTP_STATUS == 200 ]] || return 1
    BOT_FIXTURE_UUID=$uuid
    BOT_FIXTURE_TOKEN="$(_bot_field bot_token)"
    assert_ok 'registration returns a Bot token' test -n "$BOT_FIXTURE_TOKEN"
    [[ -n $BOT_FIXTURE_TOKEN ]]
}

bot_fixture_create() {
    set +x
    local query rc=0 _API_TIMEOUT=20
    [[ $BASH_SUBSHELL == 0 && -n $_bot_case ]] || return 1
    BOT_FIXTURE_UUID='' BOT_FIXTURE_TOKEN=''
    [[ -n ${BOT_CEO_UUID:-} && -n ${BOT_PM_UUID:-} && -n ${BOT_ENG_UUID:-} &&
       -n ${BOT_QA_UUID:-} && -n ${BOT_CS_UUID:-} ]] || return 1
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

# Run a transfer/sync request only for a live fixture in this case. The caller
# still checks HTTP status and response; a rejected request keeps the old owner.
bot_fixture_change_owner() {
    set +x
    local uuid=$1 new_owner=$2 i rc=0
    shift 2
    [[ $BASH_SUBSHELL == 0 && -n $_bot_case && -n $new_owner && $# -gt 0 ]] || return 1
    _bot_resident "$uuid" && return 1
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

bot_fixture_end() {
    set +x
    local entry rc=0
    [[ $BASH_SUBSHELL == 0 ]] || return 1
    BOT_FIXTURE_TOKEN='' BOT_FIXTURE_UUID='' _bot_case=''
    for entry in ${_bot_pending[@]+"${_bot_pending[@]}"}; do
        bot_fixture_delete "${entry%%:*}" || rc=1
    done
    _clear_response
    return "$rc"
}

bot_fixture_check_residents() {
    local uuid rc=0
    for uuid in "$BOT_CEO_UUID" "$BOT_PM_UUID" "$BOT_ENG_UUID" "$BOT_QA_UUID" "$BOT_CS_UUID"; do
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
