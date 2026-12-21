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
        case "$2" in
            "/bots/$first"|"/bots/$middle"|"/bots/$last") printf '%s' "$1" >> "$TMPDIR/${2#/bots/}" ;;
            *) touch "$TMPDIR/unexpected"; die 'unexpected or resident bot request' ;;
        esac
    }
    api_get() {
        if [[ $1 == /register/token ]]; then
            HTTP_STATUS=200
            RESPONSE='{"token":"dummy-t+/=","expires_at":4102444800}'
        else
            record G "$1"
            HTTP_STATUS=$mock_get_status
            RESPONSE='{}'
        fi
    }
    api_post() {
        [[ $1 == /register\?* ]] || die 'unexpected POST'
        local encoded='dummy-t%2B%2F%3D'
        [[ $1 == *"token=${encoded}"'&bot-name='* ]] || die 'bad query encoding'
        HTTP_STATUS=200
        if [[ $scenario == created ]]; then HTTP_STATUS=201; fi
        if [[ $scenario == during_post ]]; then kill -s TERM "$$"; fi
        if [[ $scenario == missing ]]; then
            RESPONSE="{\"bot_uuid\":\"$mock_uuid\"}"
        else
            RESPONSE="{\"bot_uuid\":\"$mock_uuid\",\"bot_token\":\"dummy-bot\"}"
        fi
    }
    api_delete() {
        record D "$1"
        HTTP_STATUS=$mock_delete_status
        if [[ $scenario == retry && $1 != "/bots/$middle" ]]; then HTTP_STATUS=200; fi
        RESPONSE='{}'
    }

    bot_fixture_install_traps
    bot_fixture_begin "case_$scenario"
    case $scenario in
        subshell)
            if result=$(bot_fixture_create lost); then die 'accepted subshell'; fi
            if bot_fixture_delete "$first"; then die 'accepted unowned UUID'; fi
            exit 0 ;;
        residents)
            for mock_uuid in "$BOT_CEO_UUID" "$BOT_PM_UUID" "$BOT_ENG_UUID" "$BOT_QA_UUID" "$BOT_CS_UUID"; do
                if bot_fixture_create collision; then die 'accepted resident'; fi
                if bot_fixture_delete "$mock_uuid"; then die 'allowed resident deletion'; fi
            done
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
    if grep -Eq 'dummy-(t|bot)' "$dir"/*; then die "$name leaked a token"; fi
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
    if [[ $name == retry ]]; then
        case $(<"$dir/$middle") in 'D|DG'|'DG|DG') ;; *) die 'wrong retry sequence' ;; esac
        [[ $(<"$dir/$last") == DG ]] || die 'retried an already deleted bot'
    else
        [[ ! -s $dir/$middle && ! -s $dir/$last ]] || die "$name touched unowned bots"
    fi
}

for name in success explicit missing created duplicate assertion normal; do run_case "$name" 0; done
run_case residents 0 ''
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
echo '[bot-fixture] PASS'
