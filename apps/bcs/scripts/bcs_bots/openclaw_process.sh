#!/usr/bin/env bash
# Shared by the five-bot launcher and Singlebox profile-dir bots.
openclaw_cmd_pattern() {
    local profile="${1:-}" escaped_profile
    [ -n "$profile" ] || return 1
    escaped_profile="$(printf '%s' "$profile" | sed 's/[.[\\*^$()+?{|]/\\&/g')"
    printf '^[[:space:]]*(([^[:space:]]*/)?openclaw(-gateway)?|([^[:space:]]*/)?node[[:space:]]+([^[:space:]]*/)?openclaw(-gateway|\\.[[:alnum:]]+|/[^[:space:]]*)?)[[:space:]](.*[[:space:]])?--profile([[:space:]]+|=)%s([[:space:]]|$)\n' "$escaped_profile"
}

# Node replaces argv with process.title. Only accept that exact title with
# the state directory exported by our launcher. Never log the environment.
openclaw_gateway_matches_state_dir() {
    local pid="$1" command="$2" profile_dir="$3"
    [ "$command" = openclaw-gateway ] && [ -n "$profile_dir" ] || return 1
    if [ -r "/proc/$pid/environ" ]; then
        grep -Fzxq -- "OPENCLAW_STATE_DIR=$profile_dir" "/proc/$pid/environ" 2>/dev/null
    elif [ "$(uname -s)" = Darwin ]; then
        # macOS ps renders the environment as text. Check both paths so
        # e.g. "Team" cannot match a profile named "Team Alpha".
        ps eww -p "$pid" -o command= 2>/dev/null |
            awk -v dir="$profile_dir" '
                index($0 " ", " OPENCLAW_STATE_DIR=" dir " ") &&
                index($0 " ", " OPENCLAW_CONFIG_PATH=" dir "/openclaw.json ") { found=1 }
                END { exit !found }'
    else
        return 1
    fi
}
