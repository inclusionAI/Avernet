#!/usr/bin/env bash
# Offline regression for the E2E bot fixture. Each case owns a fresh runner shell.
set -euo pipefail

first=bot_00000001
middle=bot_00000002
last=bot_00000003

die() { echo "[bot-fixture] FAIL: $*" >&2; exit 99; }

if [[ ${1:-} == --child ]]; then
    scenario=$2
    SCRIPT_DIR=$(cd "$(dirname "$0")/../../e2e-test" && pwd)
    BCS_API_BASE_URL=mock://offline
    curl() { touch "$TMPDIR/unexpected"; exit 98; }
    if [[ $scenario == residents_ext ]]; then BCS_E2E_EXT_BOT_UUID=bot_00000016; fi
    source "$SCRIPT_DIR/common.sh"
    source "$SCRIPT_DIR/bot_fixture.sh"
    printf '%s\n' "$_RESPONSE_FILE" "$_RESPONSE_HEADERS_FILE" > "$TMPDIR/files"

    BOT_CEO_UUID=bot_00000011
    BOT_PM_UUID=bot_00000012
    BOT_ENG_UUID=bot_00000013
    BOT_QA_UUID=bot_00000014
    BOT_CS_UUID=bot_00000015
    mock_uuid=$first
    mock_delete_status=200
    mock_get_status=404

    # One trace per UUID: require DELETE then GET, independent of drain order.
    record() {
        [[ -f $_RESPONSE_FILE && -f $_RESPONSE_HEADERS_FILE ]] || die 'response files removed before cleanup'
        if [[ $scenario == authority_* ]]; then
            local expected=$_AU_STAFF_B
            if [[ $2 == "/bots/$first" ]]; then expected=$current_owner; fi
            [[ $BCS_MOCK_USER_ID == "$expected" ]] || die "wrong cleanup caller for $1 $2"
        elif [[ $scenario == ensure_* ]]; then
            case $2 in
                "/bots/$requester_id") local expected=85021 trace=$first ;;
                "/bots/$private_id") local expected=85022 trace=$middle ;;
                *) die 'unexpected ensure cleanup ID' ;;
            esac
            [[ $BCS_MOCK_USER_ID == "$expected" ]] || die "wrong ensure caller for $1 $2"
            printf '%s' "$1" >> "$TMPDIR/$trace"
            return
        elif [[ $scenario == cli_* ]]; then
            [[ -f $session_dir/.bcs/session.json ]] || die 'session removed before both GET confirmations'
        fi
        case "$2" in
            "/bots/$first"|"/bots/$middle"|"/bots/$last") printf '%s' "$1" >> "$TMPDIR/${2#/bots/}" ;;
            "/groups/grp_retry"*) printf '%s' "$1" >> "$TMPDIR/grp_retry" ;;
            "/groups/grp_term"*) printf '%s:%s\n' "$1" "$2" >> "$TMPDIR/grp_term" ;;
            "/groups/grp_get_fail"*) printf '%s' "$1" >> "$TMPDIR/grp_get_fail" ;;
            *) touch "$TMPDIR/unexpected"; die 'unexpected or resident bot request' ;;
        esac
    }
    api_get() {
        if [[ $1 == /register/token ]]; then
            if [[ $scenario == authority_* ]]; then
                case $BCS_MOCK_USER_ID in
                    101) mock_uuid=$first ;;
                    202) mock_uuid=$middle ;;
                    *) die 'unexpected registration caller' ;;
                esac
            fi
            HTTP_STATUS=200
            RESPONSE='{"token":"dummy-t+/=","expires_at":4102444800}'
        else
            record G "$1"
            HTTP_STATUS=$mock_get_status
            if [[ $scenario == cli_visible && $1 == "/bots/$first" ]]; then HTTP_STATUS=200; fi
            RESPONSE='{}'
        fi
    }
    api_post() {
        [[ $1 == /register\?* ]] || die 'unexpected POST'
        local encoded='dummy-t%2B%2F%3D'
        [[ $1 == *"token=${encoded}"'&bot-name='* ]] || die 'bad query encoding'
        if [[ $scenario == cli_* && $1 == *-b ]]; then mock_uuid=$middle; fi
        HTTP_STATUS=200
        if [[ $scenario == created ]]; then HTTP_STATUS=201; fi
        if [[ $scenario == during_post ]]; then kill -s TERM "$$"; fi
        if [[ $scenario == missing || ( $scenario == authority_missing && $mock_uuid == "$middle" ) ]]; then
            RESPONSE="{\"bot_uuid\":\"$mock_uuid\"}"
        else
            RESPONSE="{\"bot_uuid\":\"$mock_uuid\",\"bot_token\":\"dummy-bot\"}"
        fi
    }
    api_delete() {
        record D "$1"
        HTTP_STATUS=$mock_delete_status
        if [[ $scenario == retry && $1 != "/bots/$middle" ]]; then HTTP_STATUS=200; fi
        if [[ $scenario == cli_retry* && $1 == "/bots/$middle" && $(<"$TMPDIR/$middle") == D ]]; then
            HTTP_STATUS=500
        fi
        if [[ $scenario == group_retry && $1 == '/groups/grp_retry?bot_id='* && $(<"$TMPDIR/grp_retry") == D ]]; then
            HTTP_STATUS=500
        fi
        RESPONSE='{}'
    }

    bot_fixture_install_traps
    bot_fixture_begin "case_$scenario"
    case $scenario in
        ensure_*)
            source "$SCRIPT_DIR/edge_permission.sh"
            requester_id='' private_id=''
            _ep_principal() { printf 'dummy-principal'; }
            api_request_headers() {
                local id=${2#/admin/bots/}
                id=${id%/ensure}
                HTTP_STATUS=200
                RESPONSE="{\"bot_uuid\":\"$id\",\"created\":true}"
                case "$1 $2" in
                    'POST /admin/bots/e2e-requester-'*/ensure)
                        [[ $3 == '{"staff_no":"85021","visibility":"protected"}' ]] || die 'wrong requester'
                        requester_id=$id
                        if [[ $scenario == ensure_term_first ]]; then kill -s TERM "$$"; fi ;;
                    'POST /admin/bots/e2e-private-'*/ensure)
                        [[ $3 == '{"staff_no":"85022","visibility":"private"}' ]] || die 'wrong private target'
                        private_id=$id
                        case $scenario in
                            ensure_fail) HTTP_STATUS=500 ;;
                            ensure_existing) RESPONSE='{"created":false}' ;;
                            ensure_invalid) RESPONSE='{"created":"true"}' ;;
                            ensure_mismatch) RESPONSE='{"created":true,"bot_uuid":"other"}' ;;
                            ensure_term_second) kill -s TERM "$$" ;;
                        esac ;;
                    'POST /openapi/v1/collaboration/friend-connections/requests')
                        [[ $scenario == ensure_success ]] || die 'continued past failed ensure'
                        HTTP_STATUS=403
                        RESPONSE='{"message":"Bot is in private mode and cannot initiate collaboration"}' ;;
                    *) die 'unexpected permission request' ;;
                esac
            }
            rc=0
            test_ep_private_bot_rejects_friend_request || rc=$?
            bot_fixture_end || die 'permission cleanup failed'
            [[ -n $private_id && $BCS_MOCK_USER_ID == 001 ]] || die 'missing second ensure or leaked owner'
            case "$scenario:$rc:$TESTS_FAILED" in
                ensure_success:0:0|ensure_fail:1:1|ensure_existing:1:1|ensure_invalid:1:1|ensure_mismatch:1:1) ;;
                *) die 'unexpected permission story result' ;;
            esac
            exit "$rc" ;;
        cli_*)
            source "$SCRIPT_DIR/cli_error_paths_story.sh"
            _cli_story_check_agents() {
                [[ $1 == "$TMPDIR/"* && $2 == "$first" && $4 == "$middle" ]] || die 'wrong CLI fixtures'
                session_dir=$1
                printf '%s\n' "$session_dir" > "$TMPDIR/session-dir"
                mkdir "$session_dir/.bcs"
                printf '{}' > "$session_dir/.bcs/session.json"
                if [[ $scenario == cli_term ]]; then kill -s TERM "$$"; fi
            }
            rc=0
            _cli_story_terminal_agents || rc=$?
            if [[ $scenario == cli_success ]]; then
                [[ $rc == 0 && $TESTS_FAILED == 0 && ! -e $session_dir ]] || die 'CLI cleanup deferred or failed'
                exit 0
            fi
            [[ $rc == 1 && $TESTS_FAILED == 1 ]] || die 'lost initial CLI cleanup failure'
            [[ -f $session_dir/.bcs/session.json ]] || die 'lost session with pending identity'
            case $scenario in
                cli_retry)
                    bot_fixture_end || die 'CLI retry failed'
                    [[ ! -e $session_dir && $TESTS_FAILED == 1 ]] || die 'retry leaked session or hid failure' ;;
                cli_retry_exit) : ;; # EXIT must retry without the story's local variables.
                cli_visible)
                    if bot_fixture_end; then die 'accepted visible CLI identity'; fi
                    [[ -f $session_dir/.bcs/session.json ]] || die 'removed unconfirmed session' ;;
                *) die 'unexpected CLI story result' ;;
            esac
            exit "$rc" ;;
        authority_*)
            BCS_MOCK_USER_ID=101 BCS_E2E_AUTHORITY_STAFF_B=202
            AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE=dummy-signing
            source "$SCRIPT_DIR/authority.sh"
            current_owner=101
            phase=registered
            # Stub unrelated collaboration assertions, not registration or cleanup.
            assert_json_eq() { :; }
            assert_json_array_contains() { :; }
            assert_contains() { :; }
            require_status() { [[ $HTTP_STATUS != 500 ]]; }
            python3() {
                if [[ $1 == */group_session_ws_probe.py ]]; then printf 'dummy-%s' "$2"
                else command python3 "$@"; fi
            }
            api_request_headers() {
                HTTP_STATUS=200
                RESPONSE='{"data":{"expires_at":123,"items":[]}}'
                case "$1 $2" in
                    "POST "*/accept)
                        current_owner=202 phase=accepted
                        if [[ $scenario == authority_term ]]; then kill -s TERM "$$"; fi ;;
                    "PUT "*/bots/"$first"/ownership)
                        [[ $4 == 'X-Avernet-Principal: dummy-app-principal' ]] || { HTTP_STATUS=403; return; }
                        case $3 in
                            '{"owner_user_id":"101"}')
                                if [[ $scenario == authority_fail_first ]]; then HTTP_STATUS=500; return; fi
                                current_owner=101 phase=restored ;;
                            '{"owner_user_id":"202"}')
                                if [[ $scenario == authority_fail_last ]]; then HTTP_STATUS=500; return; fi
                                current_owner=202 phase=synced ;;
                        esac ;;
                esac
            }
            rc=0
            set -x
            story_authority_user_journey || rc=$?
            case "$scenario:$phase:$rc" in
                authority_missing:registered:1|authority_fail_first:accepted:1|\
                authority_fail_last:restored:1|authority_success:synced:0) ;;
                *) die 'unexpected authority story outcome' ;;
            esac
            bot_fixture_end
            [[ $BCS_MOCK_USER_ID == 101 && -z $BOT_FIXTURE_TOKEN ]] || die 'leaked authority fixture state'
            exit 0 ;;
        subshell)
            if result=$(bot_fixture_create lost); then die 'accepted subshell'; fi
            if bot_fixture_delete "$first"; then die 'accepted unowned UUID'; fi
            if bot_fixture_change_owner "$first" 202 die unowned; then die 'accepted unowned transfer'; fi
            exit 0 ;;
        residents|residents_ext)
            expected=("$BOT_CEO_UUID" "$BOT_PM_UUID" "$BOT_ENG_UUID" "$BOT_QA_UUID" "$BOT_CS_UUID")
            if [[ $scenario == residents_ext ]]; then expected+=("$BCS_E2E_EXT_BOT_UUID"); fi
            for mock_uuid in "${expected[@]}"; do
                if bot_fixture_create collision; then die 'accepted resident'; fi
                # Even a stale pending entry must not authorize a resident mutation.
                _bot_pending=("$mock_uuid:0:$_bot_case")
                _bot_cleanup_users=("$BCS_MOCK_USER_ID")
                if bot_fixture_delete "$mock_uuid"; then die 'allowed resident deletion'; fi
                if bot_fixture_change_owner "$mock_uuid" 202 die resident; then die 'allowed resident transfer'; fi
                _bot_pending=() _bot_cleanup_users=()
            done
            seen=()
            api_get() {
                seen+=("${1#/bots/}")
                HTTP_STATUS=200
                RESPONSE="{\"bot_uuid\":\"${1#/bots/}\"}"
                if [[ $1 == "/bots/${mismatch:-}" ]]; then RESPONSE='{}'; fi
            }
            bot_fixture_check_residents || die 'resident identity check failed'
            [[ ${seen[*]} == "${expected[*]}" ]] || die 'wrong identity check roster'
            if [[ $scenario == residents_ext ]]; then
                mismatch=$BCS_E2E_EXT_BOT_UUID
                if bot_fixture_check_residents; then die 'missed EXT identity change'; fi
            fi
            bot_fixture_end
            exit 0 ;;
        transport)
            curl() { printf 'partial' > "$_RESPONSE_FILE"; return 28; }
            printf 'dummy-t' > "$_RESPONSE_FILE"
            printf 'dummy-bot' > "$_RESPONSE_HEADERS_FILE"
            _api_request GET /fail
            [[ $HTTP_STATUS == 000 && -z $RESPONSE && -z $RESPONSE_HEADERS ]] || die 'stale HTTP response'
            [[ ! -s $_RESPONSE_FILE && ! -s $_RESPONSE_HEADERS_FILE ]] || die 'stale response file'
            exit 0 ;;
        unsafe)
            mock_uuid=human_001
            if bot_fixture_create invalid; then die 'accepted human'; fi
            BOT_QA_UUID=''
            mock_uuid=$first
            if bot_fixture_create unknown; then die 'accepted incomplete roster'; fi
            exit 0 ;;
        missing|created)
            if bot_fixture_create incomplete; then die 'accepted malformed registration'; fi
            bot_fixture_end
            [[ $(<"$TMPDIR/$first") == DG ]] || die 'lost partial registration'
            exit 0 ;;
    esac

    set -x
    bot_fixture_create bot-one
    set +x
    [[ $BOT_FIXTURE_UUID == "$first" && $BOT_FIXTURE_TOKEN == dummy-bot ]] || die 'wrong credentials'
    case $scenario in
        duplicate)
            if bot_fixture_create duplicate; then die 'accepted duplicate'; fi
            bot_fixture_end ;;
        explicit|success)
            if result=$(bot_fixture_change_owner "$first" 202 true); then die 'accepted subshell transfer'; fi
            if [[ $scenario == explicit ]]; then bot_fixture_delete "$first"; else bot_fixture_end; fi
            [[ $(<"$TMPDIR/$first") == DG ]] || die 'cleanup deferred until EXIT'
            bot_fixture_end ;;
        assertion)
            assert_eq 'forced assertion' actual expected
            bot_fixture_end
            [[ $(<"$TMPDIR/$first") == DG ]] || die 'skipped cleanup after assertion'
            [[ $TESTS_FAILED == 1 ]] || die 'lost assertion failure' ;;
        retry)
            mock_uuid=$middle; bot_fixture_create bot-two
            mock_uuid=$last; bot_fixture_create bot-three
            mock_delete_status=403
            failed_before=$TESTS_FAILED total_before=$TESTS_TOTAL
            if bot_fixture_end > "$TMPDIR/failure" 2>&1; then die 'ignored failed DELETE'; fi
            if bot_fixture_change_owner "$middle" 202 die retry; then die 'changed retry owner'; fi
            (( TESTS_FAILED > failed_before && TESTS_TOTAL > total_before )) || die 'missing failure count'
            grep -Fq case_retry "$TMPDIR/failure" && grep -Fq "$middle" "$TMPDIR/failure" || die 'missing cleanup evidence'
            [[ $(<"$TMPDIR/$first") == DG && $(<"$TMPDIR/$last") == DG ]] || die 'incomplete drain'
            # Leave only the failed entry for the EXIT fallback.
            printf '|' >> "$TMPDIR/$middle"
            mock_delete_status=200
            exit 37 ;;
        first_absent)
            mock_delete_status=404
            if bot_fixture_end; then die 'accepted 404 on first DELETE'; fi
            [[ $(<"$TMPDIR/$first") == D ]] || die 'unexpected first DELETE sequence'
            bot_fixture_end ;;
        visible|forbidden|timeout)
            case $scenario in
                visible) mock_get_status=200 ;;
                forbidden) mock_get_status=403 ;;
                timeout) mock_get_status=000 ;;
            esac
            if bot_fixture_end; then die 'accepted unverified deletion'; fi
            [[ $(<"$TMPDIR/$first") == DG ]] || die 'expected DELETE and GET before retry'
            mock_get_status=404
            mock_delete_status=404
            bot_fixture_end ;;
        normal) exit 0 ;;
        error) false ;;
        INT|TERM) kill -s "$scenario" "$$"; die 'signal ignored' ;;
        original) mock_get_status=403; exit 42 ;;
        cleanup_error) mock_get_status=403; exit 0 ;;
        group_retry)
            GROUP_FIXTURE_CLEANUP_RETRY_DELAY=0
            group_fixture_track grp_retry "$BOT_PM_UUID"
            bot_fixture_end || die 'group cleanup retry failed'
            [[ $(<"$TMPDIR/grp_retry") == DDG ]] || die 'expected transient retry sequence DDG for group cleanup'
            exit 0 ;;
        group_get_mismatch)
            GROUP_FIXTURE_CLEANUP_RETRY_DELAY=0
            mock_delete_status=200
            mock_get_status=200
            group_fixture_track grp_get_fail "$BOT_PM_UUID"
            if group_fixture_cleanup; then die 'expected group_fixture_cleanup failure when GET != 404'; fi
            mock_get_status=404
            exit 0 ;;
        story_group_term)
            GROUP_FIXTURE_CLEANUP_RETRY_DELAY=0
            source "$SCRIPT_DIR/cli-stories.sh"
            _cli_story_run() {
                BCS_CLI_STDOUT='  ID: grp_term'
                kill -s TERM "$$"
                return 0
            }
            _cli_story_create_pm_group "term-test"
            die 'signal ignored after story group creation' ;;
        *) die 'unknown scenario' ;;
    esac
    exit 0
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
run_case() {
    local name=$1 expected=$2 trace=${3-DG} dir="$work/$1" rc=0 path
    mkdir "$dir"
    for path in "$first" "$middle" "$last"; do : > "$dir/$path"; done
    env -i PATH="$PATH" TMPDIR="$dir" "$BASH" "$0" --child "$name" > "$dir/log" 2>&1 || rc=$?
    if grep -rEq 'dummy-(t|bot|signing|principal|app-principal)' "$dir"; then die "$name leaked a token"; fi
    [[ ! -e $dir/unexpected ]] || die "$name attempted an unexpected request"
    if [[ $expected == nonzero ]]; then
        [[ $rc -gt 0 && $rc -lt 99 ]] || die "$name: expected cleanup failure, got $rc"
    elif [[ $rc != "$expected" ]]; then
        cat "$dir/log" >&2
        die "$name: expected exit $expected, got $rc"
    fi
    while IFS= read -r path; do
        [[ ! -e $path ]] || die "$name left a common.sh response file"
    done < "$dir/files"
    [[ $(<"$dir/$first") == "$trace" ]] || die "$name: expected $trace for first bot"
    if [[ $name == cli_* ]]; then
        local session_dir middle_trace=DG
        session_dir=$(<"$dir/session-dir")
        if [[ $name == cli_retry* ]]; then middle_trace=DDG; fi
        [[ $(<"$dir/$middle") == "$middle_trace" && ! -s $dir/$last ]] || die "$name: wrong CLI retry sequence"
        if [[ $name == cli_visible ]]; then
            [[ -f $session_dir/.bcs/session.json ]] || die 'EXIT removed unconfirmed session'
        else
            [[ ! -e $session_dir ]] || die "$name: leaked confirmed session"
        fi
    elif [[ $name == authority_* || $name == ensure_success || $name == ensure_term_second ]]; then
        [[ $(<"$dir/$middle") == DG && ! -s $dir/$last ]] || die "$name: wrong target cleanup"
    elif [[ $name == retry ]]; then
        case $(<"$dir/$middle") in 'D|DG'|'DG|DG') ;; *) die 'wrong retry sequence' ;; esac
        [[ $(<"$dir/$last") == DG ]] || die 'retried an already deleted bot'
    else
        [[ ! -s $dir/$middle && ! -s $dir/$last ]] || die "$name touched unowned bots"
    fi
}

for name in success explicit missing created duplicate assertion normal; do run_case "$name" 0; done
for name in authority_missing authority_fail_first authority_fail_last authority_success; do run_case "$name" 0; done
run_case authority_term 143
run_case ensure_success 0
for name in ensure_fail ensure_existing ensure_invalid ensure_mismatch; do run_case "$name" 1; done
run_case ensure_term_first 143
run_case ensure_term_second 143
run_case cli_success 0
run_case cli_retry 1
run_case cli_retry_exit 1
run_case cli_visible 1 DGDGDG
run_case cli_term 143
run_case residents 0 ''
run_case residents_ext 0 ''
run_case unsafe 0 ''
run_case transport 0 ''
run_case subshell 0 ''
run_case during_post 143
run_case first_absent 0 DDG
run_case retry 37
for name in visible forbidden timeout; do run_case "$name" 0 DGDG; done
run_case error 1
run_case INT 130
run_case TERM 143
run_case original 42
run_case cleanup_error nonzero
run_case group_retry 0
run_case group_get_mismatch 0
grep -F 'DELETE=200 GET=200' "$work/group_get_mismatch/log" >/dev/null || die 'group_get_mismatch missing GET status in log'
run_case story_group_term 143
grep -Fx "D:/groups/grp_term?bot_id=bot_00000012" "$work/story_group_term/grp_term" >/dev/null || die 'story_group_term missing DELETE with PM bot_id'
grep -Fx "G:/groups/grp_term" "$work/story_group_term/grp_term" >/dev/null || die 'story_group_term missing GET 404 verification'
echo '[bot-fixture] PASS'
