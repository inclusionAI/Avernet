#!/usr/bin/env bash
# Shared by the five-bot launcher and Singlebox profile-dir bots.
openclaw_cmd_pattern() {
    local profile="${1:-}" escaped_profile
    [ -n "$profile" ] || return 1
    escaped_profile="$(printf '%s' "$profile" | sed 's/[.[\\*^$()+?{|]/\\&/g')"
    printf '^[[:space:]]*(([^[:space:]]*/)?openclaw(-gateway)?|([^[:space:]]*/)?node[[:space:]]+([^[:space:]]*/)?openclaw(-gateway|\\.[[:alnum:]]+|/[^[:space:]]*)?)[[:space:]](.*[[:space:]])?--profile([[:space:]]+|=)%s([[:space:]]|$)\n' "$escaped_profile"
}

_openclaw_trim_ws() {
    local s="$1"
    s="${s#"${s%%[![:space:]]*}"}"
    s="${s%"${s##*[![:space:]]}"}"
    printf '%s' "$s"
}

_openclaw_canonical_dir() {
    local dir="$1"
    [ -n "$dir" ] || return 1
    (CDPATH= cd -P -- "$dir" 2>/dev/null && pwd -P) || printf '%s\n' "${dir%/}"
}

_openclaw_process_start_time() {
    local pid="$1" raw=""
    [ -n "$pid" ] || return 1
    raw="$(ps -p "$pid" -o lstart= 2>/dev/null || true)"
    _openclaw_trim_ws "$raw"
}

openclaw_gateway_instance_meta_file() {
    local profile_dir="$1"
    [ -n "$profile_dir" ] || return 1
    printf '%s/.bcs/gateway-instance.meta\n' "${profile_dir%/}"
}

openclaw_record_gateway_instance() {
    local profile_dir="$1" fallback_pid="${2:-}" port="${3:-}"
    [ -n "$profile_dir" ] || return 1
    local actual_pid="$fallback_pid" listener_pids="" start_time="" canon_dir="" meta_file tmp_file
    if [ -n "$port" ] && command -v lsof >/dev/null 2>&1; then
        listener_pids="$(lsof -w -nP -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)"
        if [ -n "$listener_pids" ]; then
            actual_pid="$(printf '%s\n' "$listener_pids" | head -1)"
        fi
    fi
    [ -n "$actual_pid" ] || return 0
    start_time="$(_openclaw_process_start_time "$actual_pid")"
    canon_dir="$(_openclaw_canonical_dir "$profile_dir")" || canon_dir="${profile_dir%/}"
    meta_file="$(openclaw_gateway_instance_meta_file "$profile_dir")"
    mkdir -p "$(dirname "$meta_file")" 2>/dev/null || return 0
    tmp_file="${meta_file}.tmp.$$"
    {
        printf 'PID=%s\n' "$actual_pid"
        printf 'START_TIME=%s\n' "$start_time"
        printf 'STATE_DIR=%s\n' "$canon_dir"
        printf 'PORT=%s\n' "$port"
    } > "$tmp_file" 2>/dev/null && mv -f "$tmp_file" "$meta_file" 2>/dev/null || rm -f "$tmp_file" 2>/dev/null || true
}

openclaw_gateway_title_matches() {
    local trimmed
    trimmed="$(_openclaw_trim_ws "${1:-}")"
    [ "$trimmed" = "openclaw-gateway" ] || [ "$trimmed" = "openclaw" ]
}

_openclaw_recorded_instance_matches() {
    local pid="$1" profile_dir="$2" expected_canon="$3"
    local meta_file rec_pid="" rec_start="" rec_dir="" cur_start="" rec_canon="" line
    meta_file="$(openclaw_gateway_instance_meta_file "$profile_dir")" || return 1
    [ -f "$meta_file" ] && [ ! -L "$meta_file" ] && [ -r "$meta_file" ] || return 1
    while IFS= read -r line; do
        case "$line" in
            PID=*) rec_pid="${line#PID=}" ;;
            START_TIME=*) rec_start="${line#START_TIME=}" ;;
            STATE_DIR=*) rec_dir="${line#STATE_DIR=}" ;;
        esac
    done < "$meta_file"
    [ -n "$rec_pid" ] && [ "$rec_pid" = "$pid" ] || return 1
    [ -n "$rec_start" ] || return 1
    cur_start="$(_openclaw_process_start_time "$pid")"
    [ -n "$cur_start" ] && [ "$cur_start" = "$rec_start" ] || return 1
    [ -n "$rec_dir" ] || return 1
    rec_canon="$(_openclaw_canonical_dir "$rec_dir")" || return 1
    [ "$rec_canon" = "$expected_canon" ]
}

# Verify a candidate OpenClaw process belongs to the expected state directory.
# Applies to both argv-preserving processes and retitled `openclaw-gateway`
# processes so same-profile instances with different OPENCLAW_STATE_DIR values
# are never stopped cross-instance. On macOS where `ps eww` omits env vars for
# retitled Node processes, falls back to the recorded instance metadata
# (PID + start time + canonical state dir). Never log the environment.
openclaw_process_matches_state_dir() {
    local pid="$1" profile_dir="$2"
    local expected_canon actual_dir="" actual_canon=""
    [ -n "$pid" ] && [ -n "$profile_dir" ] || return 1

    expected_canon="$(_openclaw_canonical_dir "$profile_dir")" || expected_canon="${profile_dir%/}"
    if [ -r "/proc/$pid/environ" ]; then
        if grep -Fzxq -- "OPENCLAW_STATE_DIR=$profile_dir" "/proc/$pid/environ" 2>/dev/null || \
           grep -Fzxq -- "OPENCLAW_STATE_DIR=$expected_canon" "/proc/$pid/environ" 2>/dev/null; then
            return 0
        fi
        actual_dir="$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null | sed -n 's/^OPENCLAW_STATE_DIR=//p' | head -1)"
        if [ -n "$actual_dir" ]; then
            actual_canon="$(_openclaw_canonical_dir "$actual_dir")" || actual_canon="${actual_dir%/}"
            [ "$actual_canon" = "$expected_canon" ]
            return $?
        fi
        _openclaw_recorded_instance_matches "$pid" "$profile_dir" "$expected_canon"
        return $?
    elif [ "$(uname -s)" = Darwin ]; then
        # macOS ps renders the environment as text when available. Check both
        # paths so e.g. "Team" cannot match a profile named "Team Alpha".
        local ps_env=""
        ps_env="$(ps eww -p "$pid" -o command= 2>/dev/null || true)"
        case " $ps_env " in
            *" OPENCLAW_STATE_DIR="*)
                printf '%s\n' "$ps_env" |
                    awk -v dir="$profile_dir" -v cdir="$expected_canon" '
                        (index($0 " ", " OPENCLAW_STATE_DIR=" dir " ") &&
                         index($0 " ", " OPENCLAW_CONFIG_PATH=" dir "/openclaw.json ")) ||
                        (index($0 " ", " OPENCLAW_STATE_DIR=" cdir " ") &&
                         index($0 " ", " OPENCLAW_CONFIG_PATH=" cdir "/openclaw.json ")) { found=1 }
                        END { exit !found }'
                return $?
                ;;
        esac
        _openclaw_recorded_instance_matches "$pid" "$profile_dir" "$expected_canon"
        return $?
    else
        _openclaw_recorded_instance_matches "$pid" "$profile_dir" "$expected_canon"
        return $?
    fi
}

# Node replaces argv with process.title (which ps may render with trailing spaces).
# Only accept that exact title with verified state directory ownership.
openclaw_gateway_matches_state_dir() {
    local pid="$1" command="$2" profile_dir="$3"
    openclaw_gateway_title_matches "$command" && [ -n "$profile_dir" ] || return 1
    openclaw_process_matches_state_dir "$pid" "$profile_dir"
}
