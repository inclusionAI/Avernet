#!/usr/bin/env bash
# Explicit identity deletion. Never entered from stop, clean or a run teardown.

# Before path normalization, an equivalent --profile-dir could have produced
# another PID file. Check those hosts too, without granting authority to kill.
bots_rule_host_stopped() {
    local manifest pid_file pid command path
    if [ "${1:-}" != all ]; then manifest="$(bots_dynamic_manifest)" || return 1; fi
    for pid_file in "$DEP_DIR"/bots_*_rule.pid; do
        [ -f "$pid_file" ] || continue
        pid="$(cat "$pid_file")" || return 1
        [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
        kill -0 "$pid" 2>/dev/null || continue
        command="$(ps -ww -p "$pid" -o command=)" || return 1
        case "$command" in
            *" run --manifest "*)
                [ "${1:-}" != all ] || return 1
                path="${command#* run --manifest }"
                path="${path%% --bcs-url *}"
                [ -f "$path" ] && [ ! "$path" -ef "$manifest" ] || return 1
                ;;
        esac
    done
}

bots_legacy_lifecycle_specs() {
    bots_specs | awk -F '|' 'BEGIN {OFS="\t"} {print $1,$2,$3,"-","-","-","-","-","legacy","resident"}'
}

bots_purge() {
    local target="${1:-}" allow="${2:-false}" specs plan="" matched=false manifest_dir="" checkpoint=""
    local name profile port source summary domains skills scopes runtime lifecycle
    if [ "$allow" = true ] && [ -z "$target" ]; then
        log_error "--allow-resident requires a single --bot-profile NAME"
        return 1
    fi
    if bots_dynamic_enabled; then
        bots_dynamic_validate_manifest || return 1
        if [ -n "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" ]; then
            log_error "Purge requires the complete profile manifest, without exclusions"
            return 1
        fi
        specs="$(bots_dynamic_specs)" || return 1
    else
        specs="$(bots_legacy_lifecycle_specs)" || return 1
    fi
    # Check all targets before the first mutation. Include non-target profiles
    # in the plan so duplicate session UUIDs cannot bypass resident protection.
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime lifecycle; do
        case "$lifecycle" in resident|ephemeral) ;; *) return 1 ;; esac
        plan="${plan}${profile}"$'\t'"${lifecycle}"$'\t'"${runtime}"$'\t'"${name}"$'\n'
        if [ -n "$target" ]; then
            [ "$profile" = "$target" ] || continue
        elif [ "$lifecycle" = resident ]; then
            continue
        fi
        if [ "$lifecycle" = resident ] && [ "$allow" != true ]; then
            log_error "Refusing to purge resident ${profile}; specify --bot-profile ${profile} --allow-resident"
            return 1
        fi
        matched=true
        if [ "$runtime" = rule ]; then
            if [ -e "$(bcs_bot_profile_dir "$profile")/openclaw.json" ]; then
                log_error "Refusing to purge rule profile ${profile}: found an OpenClaw configuration"
                return 1
            fi
            if ! bots_rule_host_stopped; then
                log_error "Stop the rule host before purging ${profile}"
                return 1
            fi
        else
            if ! check_command lsof || port_is_listening "$port"; then
                log_error "Cannot confirm ${profile} is stopped on port ${port}; stop bots first (requires lsof)"
                return 1
            fi
            if bots_dynamic_enabled && [ -f "$(bcs_bot_profile_dir "$profile")/openclaw.json" ] &&
               ! bots_dynamic_config_base_matches "$name" "$profile" "$port" "$source"; then
                log_error "Refusing to purge ${profile}: OpenClaw configuration belongs to another group"
                return 1
            fi
        fi
    done <<< "$specs"
    if [ "$matched" != true ]; then
        if [ -n "$target" ]; then log_error "Unknown bot profile: ${target}"; return 1; fi
        log_info "No ephemeral bots selected; preserving all resident identities"
        return 0
    fi
    if bots_dynamic_enabled; then
        manifest_dir="$(bots_dynamic_profile_dir)" || return 1
        checkpoint="$(bots_bootstrap_file)" || return 1
    fi
    printf '%s' "$plan" | python3 -B "$(dirname "${BASH_SOURCE[0]}")/bots_purge.py" \
        "${OPENCLAW_PROFILE_ROOT:-$HOME}" "${OPENCLAW_PROFILE_PREFIX-.openclaw-}" \
        "$BCS_PORT" "$target" "$allow" "${BCS_MOCK_USER_ID:-001}" "$manifest_dir" "$checkpoint"
}
