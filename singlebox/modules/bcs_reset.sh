#!/usr/bin/env bash
# A local database reset invalidates all sessions, not just ephemeral bots.
# Check the whole standalone profile root before stopping anything and again
# after shutdown. Do not send DELETE or clean a shared BCS deployment.
bcs_reset_files() {
    printf '%s' "$plan" | python3 -B "$(dirname "${BASH_SOURCE[0]}")/bcs_reset.py" \
        "$1" "$STANDALONE_RUNTIME_DIR" "$STANDALONE_OPENCLAW_ROOT" "$BCS_PORT" "$checkpoint"
}

bcs_reset() {
    local scope="$1" plan='' checkpoint='' specs='' state name profile port source summary domains skills scopes runtime lifecycle
    if [ "${STANDALONE_MODE:-}" != true ] || [ "${BCS_SERVER_ENV:-}" != local ] || ! check_command lsof; then
        log_error 'BCS reset requires a local standalone environment and lsof'
        return 1
    fi
    if [ "$scope" = bcs_bots ]; then
        if bots_dynamic_enabled; then
            bots_dynamic_validate_manifest || return 1
            [ -z "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" ] || { log_error 'Cannot reset a partial group'; return 1; }
            specs="$(bots_dynamic_specs)" || return 1
            checkpoint="$(bots_bootstrap_file)" || return 1
            if [ -e "$checkpoint" ] || [ -L "$checkpoint" ]; then
                state="$(bots_bootstrap_state)" || return 1
                [ -f "$checkpoint" ] && [ ! -L "$checkpoint" ] &&
                    jq -es --argjson state "$state" '. == [$state]' "$checkpoint" >/dev/null || {
                    log_error 'First-start progress does not match this group'; return 1;
                }
            fi
        else
            specs="$(bots_legacy_lifecycle_specs)" || return 1
        fi
        while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime lifecycle; do
            [ -n "$profile" ] || return 1
            plan+="${profile}"$'\t'"${runtime}"$'\t'"${name}"$'\n'
        done <<< "$specs"
    fi
    bcs_reset_files check || return 1
    if [ "$scope" = bcs_bots ]; then
        bots_clean || return 1
        while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime lifecycle; do
            if [ "$runtime" != rule ] && port_is_listening "$port"; then
                log_error "Cannot confirm ${profile} is stopped on port ${port}"
                return 1
            fi
        done <<< "$specs"
    fi
    bots_rule_host_stopped all || { log_error 'Stop remaining rule hosts before resetting BCS'; return 1; }
    bcs_stop || return 1
    if port_is_listening "$BCS_PORT"; then
        log_error "Cannot confirm BCS stopped on port ${BCS_PORT}"
        return 1
    fi
    bcs_reset_files apply || return 1
    log_info 'Local BCS SQLite database, generated configuration and selected sessions reset'
}
