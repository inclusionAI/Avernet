#!/usr/bin/env bash
# Shared by the five-bot launcher and Singlebox profile-dir bots.
openclaw_cmd_pattern() {
    local profile="${1:-}" escaped_profile
    [ -n "$profile" ] || return 1
    escaped_profile="$(printf '%s' "$profile" | sed 's/[.[\\*^$()+?{|]/\\&/g')"
    printf '^[[:space:]]*(([^[:space:]]*/)?openclaw(-gateway)?|([^[:space:]]*/)?node[[:space:]]+([^[:space:]]*/)?openclaw(-gateway|\\.[[:alnum:]]+|/[^[:space:]]*)?)[[:space:]](.*[[:space:]])?--profile([[:space:]]+|=)%s([[:space:]]|$)\n' "$escaped_profile"
}

# Verify a candidate OpenClaw process belongs to the expected state directory.
# Applies to both argv-preserving processes and retitled `openclaw-gateway`
# processes so same-profile instances with different OPENCLAW_STATE_DIR values
# are never stopped cross-instance. Never log the environment.
openclaw_process_matches_state_dir() {
    local pid="$1" profile_dir="$2"
    local expected_canon actual_dir="" actual_canon=""
    [ -n "$pid" ] && [ -n "$profile_dir" ] || return 1

    expected_canon="$( (CDPATH= cd -P -- "$profile_dir" 2>/dev/null && pwd -P) || printf '%s' "${profile_dir%/}" )"
    if [ -r "/proc/$pid/environ" ]; then
        if grep -Fzxq -- "OPENCLAW_STATE_DIR=$profile_dir" "/proc/$pid/environ" 2>/dev/null || \
           grep -Fzxq -- "OPENCLAW_STATE_DIR=$expected_canon" "/proc/$pid/environ" 2>/dev/null; then
            return 0
        fi
        actual_dir="$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null | sed -n 's/^OPENCLAW_STATE_DIR=//p' | head -1)"
        [ -n "$actual_dir" ] || return 1
        actual_canon="$( (CDPATH= cd -P -- "$actual_dir" 2>/dev/null && pwd -P) || printf '%s' "${actual_dir%/}" )"
        [ "$actual_canon" = "$expected_canon" ]
    elif [ "$(uname -s)" = Darwin ]; then
        # macOS ps renders the environment as text. Check both paths so
        # e.g. "Team" cannot match a profile named "Team Alpha".
        ps eww -p "$pid" -o command= 2>/dev/null |
            awk -v dir="$profile_dir" -v cdir="$expected_canon" '
                (index($0 " ", " OPENCLAW_STATE_DIR=" dir " ") &&
                 index($0 " ", " OPENCLAW_CONFIG_PATH=" dir "/openclaw.json ")) ||
                (index($0 " ", " OPENCLAW_STATE_DIR=" cdir " ") &&
                 index($0 " ", " OPENCLAW_CONFIG_PATH=" cdir "/openclaw.json ")) { found=1 }
                END { exit !found }'
    else
        return 1
    fi
}

# Node replaces argv with process.title. Only accept that exact title with
# the state directory exported by our launcher. Never log the environment.
openclaw_gateway_matches_state_dir() {
    local pid="$1" command="$2" profile_dir="$3"
    [ "$command" = openclaw-gateway ] && [ -n "$profile_dir" ] || return 1
    openclaw_process_matches_state_dir "$pid" "$profile_dir"
}
