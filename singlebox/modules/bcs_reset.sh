#!/usr/bin/env bash
# A local database reset invalidates all sessions, not just ephemeral bots.
# Check the whole standalone profile root before stopping anything and again
# after shutdown. Do not send DELETE or clean a shared BCS deployment.
bcs_reset_files() {
    printf '%s' "$plan" | python3 -B "$(dirname "${BASH_SOURCE[0]}")/bcs_reset.py" \
        "$1" "$STANDALONE_RUNTIME_DIR" "$STANDALONE_OPENCLAW_ROOT" "$BCS_PORT" "$checkpoint" \
        "${LOCAL_BOTS_DIR}" "${RUNTIME_DATA_DIR}/.baas-bcs-sessions"
}

bcs_reset_validate_openclaw_configs() {
    local name profile port source summary domains skills scopes runtime lifecycle
    local profile_dir config saved_port
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime lifecycle; do
        profile_dir="$(bcs_bot_profile_dir "$profile")"
        config="${profile_dir}/openclaw.json"
        if [ "$runtime" = rule ]; then
            if [ -e "$config" ] || [ -L "$config" ]; then
                log_error "Refusing BCS reset: rule profile ${profile} still has an OpenClaw configuration: ${config}"
                return 1
            fi
            continue
        fi
        [ "$runtime" = openclaw ] || continue
        [ -e "$config" ] || [ -L "$config" ] || continue
        if [ -L "$config" ] || [ ! -f "$config" ]; then
            log_error "Refusing BCS reset: unsafe OpenClaw configuration: ${config}"
            return 1
        fi
        if ! bots_dynamic_config_base_matches "$name" "$profile" "$port" "$source"; then
            saved_port="$(jq -r '.gateway.port // "unknown"' "$config" 2>/dev/null || echo unknown)"
            log_error "Refusing BCS reset: ${name} gateway port/config mismatch (manifest port ${port}, saved port ${saved_port}): ${config}"
            return 1
        fi
    done < <(bots_dynamic_specs)
}

bcs_reset_validate_legacy_openclaw_configs() {
    local name profile port profile_dir config saved_port
    while IFS='|' read -r name profile port; do
        [ -n "$profile" ] || continue
        profile_dir="$(bcs_bot_profile_dir "$profile")"
        config="${profile_dir}/openclaw.json"
        [ -e "$config" ] || [ -L "$config" ] || continue
        if [ -L "$config" ] || [ ! -f "$config" ]; then
            log_error "Refusing BCS reset: unsafe OpenClaw configuration: ${config}"
            return 1
        fi
        saved_port="$(jq -r '.gateway.port // empty' "$config" 2>/dev/null)" || saved_port=""
        if [ "$saved_port" != "$port" ]; then
            log_error "Refusing BCS reset: ${name} gateway port mismatch (current port ${port}, saved port ${saved_port:-unknown}): ${config}"
            return 1
        fi
    done < <(bots_specs)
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
    if [ "$scope" = bcs_bots ]; then
        if bots_dynamic_enabled; then
            bcs_reset_validate_openclaw_configs || return 1
        else
            bcs_reset_validate_legacy_openclaw_configs || return 1
        fi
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
        if bots_dynamic_enabled; then
            bcs_reset_validate_openclaw_configs || return 1
        else
            bcs_reset_validate_legacy_openclaw_configs || return 1
        fi
    fi
    bots_rule_host_stopped all || { log_error 'Stop remaining rule hosts before resetting BCS'; return 1; }
    bcs_stop || return 1
    if port_is_listening "$BCS_PORT"; then
        log_error "Cannot confirm BCS stopped on port ${BCS_PORT}"
        return 1
    fi
    if [ "$scope" = bcs_bots ]; then
        if bots_dynamic_enabled; then
            bcs_reset_validate_openclaw_configs || return 1
        else
            bcs_reset_validate_legacy_openclaw_configs || return 1
        fi
    fi
    bcs_reset_files apply || return 1
    log_info 'Local BCS SQLite database, generated configuration and selected sessions reset'
}
