#!/usr/bin/env bash
# singlebox/modules/bots.sh — Local 5 OpenClaw bot gateway module
[[ -n "${_BOTS_SH_LOADED:-}" ]] && return 0
_BOTS_SH_LOADED=1

bots_stack_script() {
    local stack_script="${BCS_DIR}/scripts/start_bcs_bots.sh"
    if [ ! -x "$stack_script" ]; then
        log_error "5bot stack script not executable: ${stack_script}"
        return 1
    fi
    echo "$stack_script"
}

source "$(dirname "${BASH_SOURCE[0]}")/bots_manifest.sh" || return $?
source "$(dirname "${BASH_SOURCE[0]}")/bots_openclaw.sh" || return $?

bots_bcn_plugin_load_dir() {
    if [ "$(bcn_plugin_mode)" = "npm" ]; then
        if ! bcn_plugin_resolve_npm_dir; then
            log_error "BCN plugin (npm mode) not installed; run setup first"
            return 1
        fi
        return 0
    fi

    local plugin_src="${PROJECT_ROOT}/apps/bcs/crates/plugins/openclaw-channel-bcn"
    local plugin_package="${plugin_src}/package"
    if [ -f "${plugin_src}/openclaw.plugin.json" ] && [ -f "${plugin_src}/dist/esm/index.js" ]; then
        printf '%s\n' "$plugin_src"
    elif [ -f "${plugin_package}/openclaw.plugin.json" ] && [ -f "${plugin_package}/dist/esm/index.js" ]; then
        printf '%s\n' "$plugin_package"
    else
        printf '%s\n' "$plugin_src"
    fi
}

bots_dynamic_wait_ready() {
    local max_wait="${1:-120}"
    local elapsed=0
    local missing=""
    while [ "$elapsed" -lt "$max_wait" ]; do
        local all_ready=true
        missing=""
        local name profile port source summary domains skills scopes runtime session_file
        while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
            session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
            if [ "$runtime" = "rule" ]; then
                if ! bots_dynamic_rule_profile_ready "$profile"; then
                    all_ready=false
                    missing="${missing}${name}:rule connection; "
                    continue
                fi
            else
                if ! port_is_listening "$port"; then
                    all_ready=false
                    missing="${missing}${name}:port ${port}; "
                    continue
                fi
            fi
            if ! session_has_token "$session_file"; then
                all_ready=false
                missing="${missing}${name}:token; "
            fi
        done < <(bots_dynamic_specs)

        if [ "$all_ready" = true ]; then
            return 0
        fi

        if [ "$elapsed" -eq 0 ] || [ $((elapsed % 10)) -eq 0 ]; then
            log_info "Waiting for dynamic OpenClaw bots to become ready: ${missing}"
        fi
        sleep 1
        elapsed=$((elapsed + 1))
    done

    log_warn "Dynamic OpenClaw bots not ready after ${max_wait}s: ${missing}"
    return 1
}

bots_dynamic_onboard() {
    set +x  # Never trace session tokens.
    local mode="${1:-all}"
    local bcs_cli; bcs_cli="$(bcs_cli_path)"
    local name profile port source summary domains skills scopes runtime lifecycle profile_dir session_file token

    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        profile_dir="$(bcs_bot_profile_dir "$profile")"
        session_file="${profile_dir}/.bcs/session.json"
        if [ "$mode" = "existing" ] && [ ! -e "$session_file" ] && [ ! -L "$session_file" ]; then
            lifecycle="$(bots_dynamic_profile_lifecycle "$profile")"
            if [ "$lifecycle" = "ephemeral" ]; then
                continue
            fi
        fi
        token="$(bots_session_token "$session_file")"
        if [ -z "$token" ]; then
            log_error "Cannot onboard ${name}: session token not found at ${session_file}"
            return 1
        fi

        log_info "Onboarding ${name}..."
        if ! BOT_DATA_DIR="$profile_dir" BCS_API_BASE_URL="http://127.0.0.1:${BCS_PORT}" \
            "$bcs_cli" --url "http://127.0.0.1:${BCS_PORT}" onboard \
                --token "$token" \
                --name "$name" \
                --summary "$summary" \
                --domains "$domains" \
                --skills "$skills" \
                --scopes "$scopes" >> "$(bots_dynamic_log_file)" 2>&1; then
            log_error "${name} onboard failed; check $(bots_dynamic_log_file)"
            return 1
        fi

        if ! BOT_DATA_DIR="$profile_dir" BCS_API_BASE_URL="http://127.0.0.1:${BCS_PORT}" \
            "$bcs_cli" --url "http://127.0.0.1:${BCS_PORT}" visibility set --value public >> "$(bots_dynamic_log_file)" 2>&1; then
            log_error "Failed to set visibility=public for ${name}; check $(bots_dynamic_log_file)"
            return 1
        fi
    done < <(bots_dynamic_specs)
}

bots_dynamic_enable_fusion() {
    local bcsfuse_url bcsfuse_token bcsfuse_env_file
    bcsfuse_url="http://127.0.0.1:${BCSFUSE_PORT:-8765}"

    # Prefer the caller's env var, then the value bcsfuse actually loaded from
    # its runtime .env.local, then the open-core default. This avoids silently
    # 401-ing when the user changed BCSFUSE_AUTH_TOKEN in bcsfuse's env file.
    bcsfuse_token="${BCSFUSE_AUTH_TOKEN:-}"
    if [ -z "$bcsfuse_token" ] && [ -n "${BCSFUSE_DIR:-}" ]; then
        bcsfuse_env_file="${BCSFUSE_DIR}/.runtime/env/.env.local"
        if [ -f "$bcsfuse_env_file" ]; then
            bcsfuse_token="$(bash -c 'set -a; source "$1" >/dev/null 2>&1; echo "${BCSFUSE_AUTH_TOKEN:-}"' _ "$bcsfuse_env_file")"
        fi
    fi
    if [ -z "$bcsfuse_token" ]; then
        bcsfuse_token="dev-opencore-token"
    fi

    if ! curl -sf --max-time 2 "${bcsfuse_url}/health" >/dev/null 2>&1; then
        log_warn "bcsfuse not reachable at ${bcsfuse_url}; skipping fusion_enable for ${BOTS_PROFILE_DIR}"
        return 0
    fi

    local name profile port source summary domains skills scopes runtime session_file bot_uuid response status body failed=false
    log_info "Enabling bcsfuse profile fusion for dynamic bots..."
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        [ "$runtime" = "openclaw" ] || continue
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        bot_uuid="$(bots_session_bot_uuid "$session_file")"
        if [ -z "$bot_uuid" ]; then
            log_warn "No bot_uuid for ${name}; skipping fusion_enable"
            continue
        fi

        response="$(curl -s -w "\n%{http_code}" -X PUT "${bcsfuse_url}/v1/workers/${bot_uuid}/config" \
            -H "Authorization: Bearer ${bcsfuse_token}" \
            -H "Content-Type: application/json" \
            -d '{"fusion_enable":true}' 2>/dev/null)"
        status="${response##*$'\n'}"
        body="${response%$'\n'*}"

        case "$status" in
            200|204)
                log_info "Profile fusion enabled for ${name} (${bot_uuid})"
                ;;
            401)
                log_error "Failed to enable profile fusion for ${name} (${bot_uuid}): HTTP 401 (token mismatch). Check BCSFUSE_AUTH_TOKEN or ${bcsfuse_env_file:-bcsfuse env file}."
                failed=true
                ;;
            *)
                log_warn "Failed to enable profile fusion for ${name} (${bot_uuid}): HTTP ${status}: ${body}"
                ;;
        esac
    done < <(bots_dynamic_specs)

    if [ "$failed" = true ]; then
        return 1
    fi
    return 0
}

bots_dynamic_capture_session_uuids() {
    local snapshot="$1"
    local sessions_dir
    sessions_dir="$(bots_session_snapshot_dir "$snapshot")"

    : > "$snapshot"
    mkdir -m 700 "$sessions_dir" || return 1

    local name profile port source summary domains skills scopes runtime session_file bot_uuid token_present
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        bot_uuid="$(bots_session_bot_uuid "$session_file")"
        if session_has_token "$session_file"; then
            token_present=1
        else
            token_present=0
        fi
        printf '%s|%s|%s|%s\n' "$name" "$profile" "$bot_uuid" "$token_present" >> "$snapshot"
        if [ -f "$session_file" ]; then
            cp "$session_file" "${sessions_dir}/${profile}.session.json" || return 1
        fi
    done < <(bots_dynamic_specs)
}

bots_dynamic_preflight_existing_sessions() {
    local token_count=0
    local missing_resident_count=0
    local missing_ephemeral_count=0
    local name profile port source summary domains skills scopes runtime lifecycle session_file reset_cmd
    reset_cmd="$(singlebox_cmd clean bcs_bots) --profile-dir ${BOTS_PROFILE_DIR}"

    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        lifecycle="$(bots_dynamic_profile_lifecycle "$profile")"
        if session_has_token "$session_file"; then
            token_count=$((token_count + 1))
        elif [ -e "$session_file" ] || [ -L "$session_file" ]; then
            log_error "${profile}: refusing to overwrite an unusable session at ${session_file}"
            log_error "Inspect ${session_file} or run ${reset_cmd} to reset this bot group and the local BCS database."
            return 1
        elif [ "$lifecycle" = "ephemeral" ]; then
            missing_ephemeral_count=$((missing_ephemeral_count + 1))
        else
            missing_resident_count=$((missing_resident_count + 1))
        fi
    done < <(bots_dynamic_specs)

    if [ "$token_count" -eq 0 ]; then
        return 0
    fi
    if [ "$missing_resident_count" -ne 0 ]; then
        log_error "Partial dynamic bot sessions detected: ${token_count} profile(s) have tokens, ${missing_resident_count} resident profile(s) do not."
        log_error "Refusing to start because that would create missing bot identities implicitly."
        log_error "Run ${reset_cmd} if you intend to reset this bot group and the local BCS database."
        return 1
    fi

    if [ "$missing_ephemeral_count" -gt 0 ]; then
        log_info "Detected ${missing_ephemeral_count} ephemeral profile(s) without sessions (e.g. from legacy purge bots); preserving resident identities and BCS database while re-registering ephemeral bot(s)."
    fi
    log_info "Validating existing dynamic bot session tokens before starting gateways..."
    bots_dynamic_onboard existing
}

bots_dynamic_validate_session_uuids() {
    local snapshot="$1"
    local changed=false
    local name profile before before_token after session_file

    while IFS='|' read -r name profile before before_token; do
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        after="$(bots_session_bot_uuid "$session_file")"
        if [ -n "$before" ] && [ -n "$after" ] && [ "$after" != "$before" ]; then
            log_error "${name} bot_uuid changed during start: ${before} -> ${after}"
            changed=true
        elif [ -z "$before" ] && [ "$before_token" = "1" ] && [ -n "$after" ]; then
            log_error "${name} received a new bot_uuid during start even though an existing session token was present: ${after}"
            changed=true
        fi
    done < "$snapshot"

    if [ "$changed" = true ]; then
        log_error "Refusing to onboard newly generated bot identities."
        log_error "This usually means BCS data was cleaned while bot session tokens were kept."
        return 1
    fi

    return 0
}

bots_dynamic_setup() {
    bots_dynamic_validate_manifest || return 1
    mkdir -p "${LOG_DIR}"
    : > "$(bots_dynamic_log_file)"
    if [ "$(bots_dynamic_manifest_version)" = "2" ] && bots_dynamic_has_runtime rule; then
        bots_dynamic_validate_v2_manifest || return 1
    fi
    bots_dynamic_check_ports_free || return 1
    if bots_dynamic_has_runtime openclaw; then
        setup_bcn_plugin || return 1
    fi
    log_info "Dynamic bot profile directory is valid: $(bots_dynamic_profile_dir)"
    log_info "Dynamic bot count: $(bots_dynamic_count)"
}

bots_dynamic_start() {
    bots_dynamic_validate_manifest || return 1
    resolve_bcs_server_env
    mkdir -p "${LOG_DIR}"
    ensure_local_no_proxy
    : > "$(bots_dynamic_log_file)"

    if bots_dynamic_group_fully_running; then
        log_error "Dynamic bot group is already running from --profile-dir ${BOTS_PROFILE_DIR}."
        log_error "Use $(singlebox_cmd restart bots) --profile-dir ${BOTS_PROFILE_DIR}, or clean it with $(singlebox_cmd clean bots) --profile-dir ${BOTS_PROFILE_DIR}."
        return 1
    fi
    bots_dynamic_check_profile_configs || return 1
    bots_dynamic_check_ports_free || return 1

    if [ "$(bots_dynamic_manifest_version)" = "2" ] && bots_dynamic_has_runtime rule; then
        bots_dynamic_validate_v2_manifest || return 1
    fi
    if bots_dynamic_has_runtime openclaw; then
        setup_bcn_plugin || return 1
    fi

    local name profile port source summary domains skills scopes runtime
    log_info "Preparing $(bots_dynamic_count) bot profile(s) from ${BOTS_PROFILE_DIR}..."
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        if [ "$runtime" = "rule" ]; then
            if ! mkdir -p "$(bcs_bot_profile_dir "$profile")/.bcs"; then
                log_error "Failed to prepare rule bot profile: ${name}"
                return 1
            fi
        elif ! bots_dynamic_setup_profile "$name" "$profile" "$port" "$source" "$summary" "$domains" "$skills" "$scopes"; then
            log_error "Failed to prepare dynamic bot profile: ${name}"
            return 1
        fi
    done < <(bots_dynamic_specs)

    if ! bcs_health_ready; then
        log_error "BCS is not running on port ${BCS_PORT}. Profiles were prepared; start BCS first: $(singlebox_cmd start bcs)"
        return 1
    fi
    bots_dynamic_preflight_existing_sessions || return 1

    local snapshot
    snapshot="$(mktemp -t bcs-dynamic-bots-session.XXXXXX 2>/dev/null || true)"
    if [ -z "$snapshot" ]; then
        log_error "Failed to create temporary session snapshot"
        return 1
    fi
    bots_dynamic_capture_session_uuids "$snapshot" || return 1

    local rule_host_started=false
    if bots_dynamic_has_runtime rule; then
        if ! bots_dynamic_start_rule_host; then
            bots_restore_session_snapshot "$snapshot"
            bots_remove_session_snapshot "$snapshot"
            return 1
        fi
        rule_host_started=true
    fi

    log_info "Starting configured bot runtime(s) from ${BOTS_PROFILE_DIR}..."
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        [ "$runtime" = "openclaw" ] || continue
        if ! bots_dynamic_start_openclaw "$name" "$profile" "$port" "$(dirname "$(bots_dynamic_log_file)")/${profile}.log" "$source"; then
            if [ "$rule_host_started" = true ]; then
                bots_dynamic_stop_rule_host
            fi
            bots_restore_session_snapshot "$snapshot"
            bots_remove_session_snapshot "$snapshot"
            return 1
        fi
    done < <(bots_dynamic_specs)

    if ! bots_dynamic_wait_ready "${BCS_LOCAL_BOTS_READY_TIMEOUT:-120}"; then
        if [ "$rule_host_started" = true ]; then
            bots_dynamic_stop_rule_host
        fi
        bots_restore_session_snapshot "$snapshot"
        bots_remove_session_snapshot "$snapshot"
        log_error "Dynamic bots did not become ready; check $(bots_dynamic_log_file) and $(bots_dynamic_rule_log_file)"
        return 1
    fi
    if ! bots_dynamic_validate_session_uuids "$snapshot"; then
        if [ "$rule_host_started" = true ]; then
            bots_dynamic_stop_rule_host
        fi
        bots_restore_session_snapshot "$snapshot"
        bots_remove_session_snapshot "$snapshot"
        return 1
    fi
    bots_remove_session_snapshot "$snapshot"

    if ! bots_dynamic_onboard; then
        return 1
    fi
    log_info "Dynamic bots onboarded"

    if bots_dynamic_fusion_enabled; then
        if ! bots_dynamic_enable_fusion; then
            log_error "Dynamic bots onboarded but failed to enable bcsfuse fusion. Fix BCSFUSE_AUTH_TOKEN or set bcsfuse.fusion_enable=false in bots.json."
            return 1
        fi
    else
        log_info "bcsfuse fusion not enabled for profile ${BOTS_PROFILE_DIR}; skipping fusion_enable (set bcsfuse.fusion_enable=true in bots.json or BCSFUSE_FORCE_ENABLE_FUSION=1 to opt in)"
    fi
}

bots_dynamic_stop() {
    source "$(dirname "${BASH_SOURCE[0]}")/../../apps/bcs/scripts/bcs_bots/openclaw_process.sh" || return 1
    bots_dynamic_validate_manifest || return 1
    mkdir -p "${LOG_DIR}" || return 1

    local name profile port source summary domains skills scopes runtime profile_dir saved_port openclaw_pattern probe_rc
    log_info "Stopping dynamic bot runtime(s) from ${BOTS_PROFILE_DIR}..."
    # Always stop any running rule host tracked for this profile dir, even if
    # rule bots were removed from bots.json after startup.
    bots_dynamic_stop_rule_host || return 1
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        profile_dir="$(bcs_bot_profile_dir "$profile")"
        openclaw_pattern="$(openclaw_cmd_pattern "$profile")" || return 1
        if [ "$runtime" = "openclaw" ]; then
            probe_rc=0
            port_is_listening "$port" || probe_rc=$?
            if [ "$probe_rc" -eq 0 ]; then
                if bots_dynamic_config_matches "$name" "$profile" "$port" "$source"; then
                    stop_port_processes_if_owned "$port" "${PROJECT_ROOT}" "${name} OpenClaw bot" "$openclaw_pattern" strict "$profile_dir" || return 1
                else
                    log_error "Refusing to stop ${name} port ${port}: listener does not match this --profile-dir bot config"
                    return 1
                fi
            elif [ "$probe_rc" -ne 1 ]; then
                log_error "Failed to probe ${name} port ${port} while stopping dynamic bots (probe exit=${probe_rc})"
                return 1
            fi
        fi
        if [ -e "${profile_dir}/openclaw.json" ] || [ -L "${profile_dir}/openclaw.json" ]; then
            saved_port="$(bots_dynamic_saved_gateway_port "${profile_dir}/openclaw.json")" || return 1
            if [ -n "$saved_port" ] && { [ "$runtime" != "openclaw" ] || [ "$saved_port" != "$port" ]; }; then
                probe_rc=0
                port_is_listening "$saved_port" || probe_rc=$?
                if [ "$probe_rc" -eq 0 ]; then
                    stop_port_processes_if_owned "$saved_port" "${PROJECT_ROOT}" "${name} OpenClaw bot (saved port)" "$openclaw_pattern" strict "$profile_dir" || return 1
                elif [ "$probe_rc" -ne 1 ]; then
                    log_error "Failed to probe ${name} saved gateway port ${saved_port} while stopping dynamic bots (probe exit=${probe_rc})"
                    return 1
                fi
            fi
        fi
    done < <(bots_dynamic_specs)
    log_info "Dynamic bots stopped"
}

bots_dynamic_saved_gateway_port() {
    local config_file="$1" raw
    [ -e "$config_file" ] || [ -L "$config_file" ] || return 0
    if [ ! -f "$config_file" ] || [ -L "$config_file" ]; then
        log_error "Refusing to read non-regular OpenClaw config: ${config_file}"
        return 1
    fi
    if ! raw="$(jq -s -r '
        if length != 1 or (.[0] | type != "object") then
            error("not a single JSON object")
        else
            .[0]
            | if (has("gateway") | not) or .gateway == null then
                ""
              elif (.gateway | type != "object") then
                error("gateway is not an object")
              elif (.gateway | has("port") | not) or .gateway.port == null then
                ""
              elif (.gateway.port | type != "number") or (.gateway.port != (.gateway.port | floor)) then
                error("gateway.port is not an integer")
              else
                (.gateway.port | tostring)
              end
        end
    ' "$config_file" 2>/dev/null)"; then
        log_error "Refusing to proceed with empty, unreadable, or corrupted OpenClaw config: ${config_file}"
        return 1
    fi
    [ -n "$raw" ] || return 0
    case "$raw" in
        ''|*[!0-9]*)
            log_error "Invalid saved gateway port in ${config_file}: ${raw}"
            return 1
            ;;
    esac
    if [ "$raw" -lt 1 ] || [ "$raw" -gt 65535 ]; then
        log_error "Saved gateway port out of range (1..65535) in ${config_file}: ${raw}"
        return 1
    fi
    printf '%s\n' "$raw"
}

bots_dynamic_clean() {
    bots_dynamic_validate_manifest || return 1
    local specs
    specs="$(bots_dynamic_specs)" || return 1
    bots_dynamic_stop || return 1
    if bots_dynamic_rule_process_matches; then
        log_error "Refusing to clean rule bot runtime files while rule host is still running"
        return 1
    fi

    local name profile port source summary domains skills scopes runtime
    log_info "Cleaning dynamic bot runtime logs from ${BOTS_PROFILE_DIR}..."
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        if [ "$runtime" = "openclaw" ]; then
            rm -f -- "$(dirname "$(bots_dynamic_log_file)")/${profile}.log" || return 1
        fi
    done <<< "$specs"
    rm -f -- "$(bots_dynamic_log_file)" "$(bots_dynamic_rule_log_file)" \
        "$(bots_dynamic_rule_status_file)" || return 1
    log_info "Dynamic bot runtime logs cleaned; profiles, sessions, and workspaces preserved"
}

bots_dynamic_reset_preflight() {
    bots_dynamic_validate_manifest || return 1
    local specs
    specs="$(bots_dynamic_specs)" || return 1

    local name profile port source summary domains skills scopes runtime profile_dir workspace_dir saved_port
    local profile_root workspace_root profile_stop workspace_stop needs_lsof=false
    profile_root="${OPENCLAW_PROFILE_ROOT:-$HOME}"
    workspace_root="$(bots_dynamic_workspace_root)"
    profile_stop="$profile_root"
    workspace_stop="$workspace_root"

    if bots_dynamic_has_runtime openclaw; then
        needs_lsof=true
    fi
    if [ -n "${STANDALONE_OPENCLAW_ROOT:-}" ]; then
        if ! path_is_safe_cleanup_target "${STANDALONE_OPENCLAW_ROOT}" "${STANDALONE_OPENCLAW_ROOT}"; then
            log_error "Refusing to reset unsafe STANDALONE_OPENCLAW_ROOT: ${STANDALONE_OPENCLAW_ROOT}"
            return 1
        fi
        case "${profile_root%/}/" in
            "${STANDALONE_OPENCLAW_ROOT%/}/"*) profile_stop="${STANDALONE_OPENCLAW_ROOT}" ;;
        esac
        case "${workspace_root%/}/" in
            "${STANDALONE_OPENCLAW_ROOT%/}/"*) workspace_stop="${STANDALONE_OPENCLAW_ROOT}" ;;
        esac
    fi
    if ! path_is_safe_cleanup_target "$profile_root" "$profile_stop"; then
        log_error "Refusing to reset unsafe bot profile root: ${profile_root}"
        return 1
    fi

    # Pre-check all paths, directory writability, saved openclaw.json configs,
    # and lsof availability before stopping or deleting anything.
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        profile_dir="$(bcs_bot_profile_dir "$profile")"
        if ! path_is_safe_cleanup_target "$profile_dir" "$profile_stop"; then
            log_error "Refusing to reset unsafe bot profile directory: ${profile_dir}"
            return 1
        fi
        path_allows_recursive_deletion "$profile_dir" "${name} bot profile directory" || return 1
        if [ -e "${profile_dir}/openclaw.json" ] || [ -L "${profile_dir}/openclaw.json" ]; then
            needs_lsof=true
            bots_dynamic_saved_gateway_port "${profile_dir}/openclaw.json" >/dev/null || return 1
        fi
        if [ "$runtime" = "openclaw" ]; then
            if ! path_is_safe_cleanup_target "$workspace_root" "$workspace_stop"; then
                log_error "Refusing to reset unsafe bot workspace root: ${workspace_root}"
                return 1
            fi
            workspace_dir="$(bots_dynamic_workspace_dir "$name" "$profile" "$source")"
            if ! path_is_safe_cleanup_target "$workspace_dir" "$workspace_stop"; then
                log_error "Refusing to reset unsafe bot workspace directory: ${workspace_dir}"
                return 1
            fi
            path_allows_recursive_deletion "$workspace_dir" "${name} bot workspace directory" || return 1
        fi
    done <<< "$specs"

    if [ "$needs_lsof" = true ]; then
        if ! check_command lsof; then
            log_error "Cannot verify OpenClaw bot shutdown without lsof"
            return 1
        fi
    fi

    bots_dynamic_check_rule_profile_ownership || return 1
    bots_dynamic_stop || return 1
    if bots_dynamic_rule_process_matches; then
        log_error "Refusing to reset dynamic bots while rule host is still running"
        return 1
    fi

    # Verify all configured runtimes (including any previously persisted gateway
    # port in openclaw.json, even if the profile switched to rule runtime) are stopped.
    local probe_rc
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        profile_dir="$(bcs_bot_profile_dir "$profile")"
        if [ "$runtime" = "openclaw" ]; then
            probe_rc=0
            port_is_listening "$port" || probe_rc=$?
            if [ "$probe_rc" -eq 0 ]; then
                log_error "Refusing to reset ${name} (${profile}): port ${port} is still listening"
                return 1
            elif [ "$probe_rc" -ne 1 ]; then
                log_error "Refusing to reset ${name} (${profile}): failed to verify port ${port} is stopped (probe exit=${probe_rc})"
                return 1
            fi
        fi
        if [ -e "${profile_dir}/openclaw.json" ] || [ -L "${profile_dir}/openclaw.json" ]; then
            saved_port="$(bots_dynamic_saved_gateway_port "${profile_dir}/openclaw.json")" || return 1
            if [ -n "$saved_port" ] && { [ "$runtime" != "openclaw" ] || [ "$saved_port" != "$port" ]; }; then
                probe_rc=0
                port_is_listening "$saved_port" || probe_rc=$?
                if [ "$probe_rc" -eq 0 ]; then
                    log_error "Refusing to reset ${name} (${profile}): saved gateway port ${saved_port} is still listening"
                    return 1
                elif [ "$probe_rc" -ne 1 ]; then
                    log_error "Refusing to reset ${name} (${profile}): failed to verify saved gateway port ${saved_port} is stopped (probe exit=${probe_rc})"
                    return 1
                fi
            fi
        fi
    done <<< "$specs"
}

bots_dynamic_reset_delete_files() {
    local specs
    specs="$(bots_dynamic_specs)" || return 1
    local name profile port source summary domains skills scopes runtime profile_dir workspace_dir
    log_info "Resetting dynamic bot profiles, sessions, and workspaces from ${BOTS_PROFILE_DIR}..."
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        profile_dir="$(bcs_bot_profile_dir "$profile")"
        if [ "$runtime" = "openclaw" ]; then
            workspace_dir="$(bots_dynamic_workspace_dir "$name" "$profile" "$source")"
            rm -rf -- "$profile_dir" "$workspace_dir" || return 1
            rm -f -- "$(dirname "$(bots_dynamic_log_file)")/${profile}.log" || return 1
        else
            rm -rf -- "$profile_dir" || return 1
        fi
    done <<< "$specs"
    rm -f -- "$(bots_dynamic_log_file)" "$(bots_dynamic_rule_log_file)" \
        "$(bots_dynamic_rule_status_file)" || return 1
    log_info "Dynamic bot local state reset"
}

bots_dynamic_reset() {
    bots_dynamic_reset_preflight || return 1
    bots_dynamic_reset_delete_files
}

bots_dynamic_status() {
    bots_dynamic_validate_manifest || return 1
    echo "  Bots (--profile-dir ${BOTS_PROFILE_DIR}):"

    local name profile port source summary domains skills scopes runtime session_file bot_uuid behavior probe_rc status_rc=0
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        bot_uuid="$(bots_session_bot_uuid "$session_file")"
        if [ "$runtime" = "rule" ] && bots_dynamic_rule_profile_ready "$profile"; then
            behavior="$(bots_dynamic_rule_profile_behavior "$profile")"
            if [ -n "$bot_uuid" ]; then
                echo "    ${name}: Running (runtime: rule, behavior: ${behavior}, profile: ${profile}, bot_uuid: ${bot_uuid})"
            else
                echo "    ${name}: Connected (runtime: rule, behavior: ${behavior}, profile: ${profile}, session: missing bot_uuid)"
            fi
        elif [ "$runtime" = "rule" ]; then
            echo "    ${name}: Stopped (runtime: rule, profile: ${profile})"
        else
            probe_rc=0
            port_is_listening "$port" || probe_rc=$?
            if [ "$probe_rc" -eq 0 ]; then
                if [ -n "$bot_uuid" ]; then
                    echo "    ${name}: Running (port: ${port}, profile: ${profile}, bot_uuid: ${bot_uuid})"
                else
                    echo "    ${name}: Port occupied (port: ${port}, profile: ${profile}, session: missing bot_uuid)"
                fi
            elif [ "$probe_rc" -eq 1 ]; then
                echo "    ${name}: Stopped (port: ${port}, profile: ${profile})"
            else
                echo "    ${name}: Unknown (port: ${port}, profile: ${profile}, probe exit: ${probe_rc})"
                status_rc=1
            fi
        fi
    done < <(bots_dynamic_specs)
    return "$status_rc"
}

bots_dynamic_ready() {
    bots_dynamic_validate_manifest || return 1
    bots_dynamic_wait_ready 5
}

bots_dynamic_prereqs() {
    local has_error=false

    echo -e "${CYAN}[bots:${BOTS_PROFILE_DIR}] Prerequisites${NC}"

    if check_command jq; then
        prereq_ok "jq: $(command -v jq)"
    else
        prereq_error "jq not found. Install jq before starting profile-dir bots."
        has_error=true
    fi

    if check_bcs_cli_binary; then
        prereq_ok "bcs-cli: $(bcs_cli_path)"
    elif [ "${SINGLEBOX_COMMAND:-}" = "start" ] && type -t bcs_coverage_prebuild_pending &>/dev/null && bcs_coverage_prebuild_pending; then
        prereq_ok "bcs-cli: deferred until BCS coverage prebuild completes ($(bcs_cli_path))"
    else
        prereq_error "bcs-cli not found. Run: $(singlebox_cmd setup bcs)"
        has_error=true
    fi

    if bots_dynamic_validate_manifest; then
        prereq_ok "profile-dir manifest: $(bots_dynamic_manifest)"

        if bots_dynamic_has_runtime openclaw; then
            if check_openclaw_installed; then
                prereq_ok "openclaw: $(command -v openclaw)"
            else
                prereq_error "openclaw command not found. Run: ./singlebox/singlebox.sh install-tools"
                has_error=true
            fi

            if [ "$(bcn_plugin_mode)" = "source" ]; then
                if check_node_available; then
                    prereq_ok "node: $(node --version 2>&1)"
                else
                    prereq_error "Node.js >= 22 not found (required to build BCN plugin in source mode). Install: brew install node@22 (macOS)"
                    has_error=true
                fi

                if check_command npm; then
                    prereq_ok "npm: $(npm --version 2>&1)"
                else
                    prereq_error "npm not found (required to build BCN plugin in source mode). Install Node.js 22+ with npm."
                    has_error=true
                fi
            else
                prereq_ok "BCN plugin mode: npm (source build not required)"
            fi
        fi

        if [ "$(bots_dynamic_manifest_version)" = "2" ] && bots_dynamic_has_runtime rule; then
            if [ -x "$(bots_dynamic_rule_binary)" ]; then
                prereq_ok "bcs-rule-bot: $(bots_dynamic_rule_binary)"
            elif check_command cargo; then
                prereq_ok "cargo: $(command -v cargo) (will build bcs-rule-bot)"
            else
                prereq_error "cargo not found and bcs-rule-bot has not been built"
                has_error=true
            fi
        fi
    else
        has_error=true
    fi

    if [ "$has_error" = false ]; then
        if [ "${SINGLEBOX_COMMAND:-}" = "start" ] && bots_dynamic_group_fully_running; then
            prereq_error "Dynamic bot group is already running from --profile-dir ${BOTS_PROFILE_DIR}. Use $(singlebox_cmd restart bots) --profile-dir ${BOTS_PROFILE_DIR}, or clean it with $(singlebox_cmd clean bots) --profile-dir ${BOTS_PROFILE_DIR}."
            return 1
        fi

        local name profile port source summary domains skills scopes runtime listener probe_rc
        while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
            [ "$runtime" = "openclaw" ] || continue
            probe_rc=0
            port_is_listening "$port" || probe_rc=$?
            if [ "$probe_rc" -eq 0 ]; then
                listener="$(port_listener_summary "$port")"
                prereq_error "${name} port ${port} is in use. Current listener: ${listener}"
                has_error=true
            elif [ "$probe_rc" -eq 1 ]; then
                prereq_ok "${name} port ${port} available"
            else
                prereq_error "Failed to probe ${name} port ${port} (probe exit=${probe_rc})"
                has_error=true
            fi
        done < <(bots_dynamic_specs)
    fi

    [ "$has_error" = false ]
}

bots_specs() {
    bcs_load_bot_ports
    printf '%s\n' \
        "CEO|ceo|${BOT1_PORT}" \
        "产品经理|product-manager|${BOT2_PORT}" \
        "研发|engineering|${BOT3_PORT}" \
        "验证|verification|${BOT4_PORT}" \
        "客服|customer-service|${BOT5_PORT}"
}

bots_session_bot_uuid() {
    local session_file="$1"
    [ -f "$session_file" ] || return 0
    sed -n 's/.*"bot_uuid"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$session_file" | head -n 1
}

bots_session_token() {
    local session_file="$1"
    [ -f "$session_file" ] || return 0
    sed -n 's/.*"token"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$session_file" | head -n 1
}

bots_session_snapshot_dir() {
    local snapshot="$1"
    printf '%s.sessions\n' "$snapshot"
}

bots_capture_session_uuids() {
    local snapshot="$1"
    local sessions_dir
    sessions_dir="$(bots_session_snapshot_dir "$snapshot")"

    : > "$snapshot"
    mkdir -m 700 "$sessions_dir" || return 1

    local spec name profile port session_file bot_uuid token_present
    while IFS='|' read -r name profile port; do
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        bot_uuid="$(bots_session_bot_uuid "$session_file")"
        if session_has_token "$session_file"; then
            token_present=1
        else
            token_present=0
        fi
        printf '%s|%s|%s|%s\n' "$name" "$profile" "$bot_uuid" "$token_present" >> "$snapshot"
        if [ -f "$session_file" ]; then
            cp "$session_file" "${sessions_dir}/${profile}.session.json" || return 1
        fi
    done < <(bots_specs)
}

bots_restore_session_snapshot() {
    local snapshot="$1"
    local sessions_dir
    sessions_dir="$(bots_session_snapshot_dir "$snapshot")"

    [ -f "$snapshot" ] || return 0

    local name profile before before_token session_file backup_file
    while IFS='|' read -r name profile before before_token; do
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        backup_file="${sessions_dir}/${profile}.session.json"
        if [ -f "$backup_file" ]; then
            mkdir -p "$(dirname "$session_file")"
            cp "$backup_file" "$session_file"
        fi  # Keep new sessions: remote registration may already have succeeded.
    done < "$snapshot"
}

bots_remove_session_snapshot() {
    local snapshot="$1"
    rm -f "$snapshot"
    rm -rf "$(bots_session_snapshot_dir "$snapshot")"
}

bots_validate_session_uuids() {
    local snapshot="$1"
    local changed=false
    local name profile before before_token after session_file

    while IFS='|' read -r name profile before before_token; do
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        after="$(bots_session_bot_uuid "$session_file")"
        if [ -n "$before" ] && [ -n "$after" ] && [ "$after" != "$before" ]; then
            log_error "${name} bot_uuid changed during start: ${before} -> ${after}"
            changed=true
        elif [ -z "$before" ] && [ "$before_token" = "1" ] && [ -n "$after" ]; then
            log_error "${name} received a new bot_uuid during start even though an existing session token was present: ${after}"
            changed=true
        fi
    done < "$snapshot"

    if [ "$changed" = true ]; then
        log_error "Refusing to onboard newly generated bot identities."
        log_error "This usually means BCS data was cleaned while bot session tokens were kept."
        return 1
    fi

    return 0
}

bots_preflight_existing_sessions() {
    local token_count=0
    local missing_count=0
    local spec name profile port session_file token

    while IFS='|' read -r name profile port; do
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        token="$(bots_session_token "$session_file")"
        if [ -n "$token" ]; then
            token_count=$((token_count + 1))
        else
            missing_count=$((missing_count + 1))
        fi
    done < <(bots_specs)

    if [ "$token_count" -eq 0 ]; then
        return 0
    fi

    if [ "$missing_count" -ne 0 ]; then
        log_error "Partial bot sessions detected: ${token_count} profile(s) have tokens, ${missing_count} do not."
        log_error "Refusing to start because that would create missing bot identities implicitly."
        return 1
    fi

    log_info "Validating existing bot session tokens before starting gateways..."
    if bots_run_stack_script onboard >> "${BCS_BOTS_STACK_LOG}" 2>&1; then
        return 0
    fi

    log_error "Existing bot session token was rejected by BCS; refusing to start gateways or create replacement bot identities."
    return 1
}

bots_run_stack_script() {
    local command="$1"
    local stack_script
    stack_script="$(bots_stack_script)" || return 1

    BCS_PORT="${BCS_PORT}" \
    BCS_API_BASE_URL="http://127.0.0.1:${BCS_PORT}" \
    BCS_CONFIG_DIR="${BCS_CONFIG_DIR:-${BCS_RUNTIME_CONFIG_DIR}}" \
    BCS_DATA_DIR="${BCS_DATA_DIR:-${DEP_DIR}/bcs_data}" \
    SERVER_ENV="${BCS_SERVER_ENV}" \
    BCS_AUTH_MOCK="${BCS_AUTH_MOCK:-1}" \
    BCS_MOCK_USER_ID="${BCS_MOCK_USER_ID:-001}" \
    BCS_MOCK_USER_NICK_NAME="${BCS_MOCK_USER_NICK_NAME:-admin}" \
    BCS_MOCK_USER_CHANNEL="${BCS_MOCK_USER_CHANNEL:-mock}" \
    BCS_BOTS_PRESERVE_FILES="${BCS_BOTS_PRESERVE_FILES:-1}" \
    BCS_BOT_PORT_AUTO="${BCS_BOT_PORT_AUTO}" \
    BCS_BOT_PORTS_FILE="${BCS_BOT_PORTS_FILE}" \
    BOT1_PORT="${BOT1_PORT}" \
    BOT2_PORT="${BOT2_PORT}" \
    BOT3_PORT="${BOT3_PORT}" \
    BOT4_PORT="${BOT4_PORT}" \
    BOT5_PORT="${BOT5_PORT}" \
    STANDALONE_OPENCLAW_ROOT="${STANDALONE_OPENCLAW_ROOT:-}" \
    OPENCLAW_PROFILE_ROOT="${OPENCLAW_PROFILE_ROOT:-}" \
    OPENCLAW_PROFILE_PREFIX="${OPENCLAW_PROFILE_PREFIX-.openclaw-}" \
    OPENCLAW_WORKSPACE_ROOT="${OPENCLAW_WORKSPACE_ROOT:-}" \
    OPENCLAW_WORKSPACE_LAYOUT="${OPENCLAW_WORKSPACE_LAYOUT:-}" \
    OPENCLAW_EXTENSIONS_ROOT="${OPENCLAW_EXTENSIONS_ROOT:-}" \
    OPENCLAW_EXTENSIONS_REPLACE_LINKS="${OPENCLAW_EXTENSIONS_REPLACE_LINKS:-}" \
    OPENCLAW_LOG_ROOT="${OPENCLAW_LOG_ROOT:-}" \
    BCN_PLUGIN_SOURCE="${BCN_PLUGIN_SOURCE:-source}" \
    BCN_PLUGIN_VERSION="${BCN_PLUGIN_VERSION:-latest}" \
    OPENCLAW_MODEL_CONFIG_SOURCE="${OPENCLAW_MODEL_CONFIG_SOURCE:-}" \
    SINGLEBOX_MODEL_CONFIG_FILE="${SINGLEBOX_MODEL_CONFIG_FILE:-}" \
    SINGLEBOX_MODE="${SINGLEBOX_MODE:-local}" \
    BCS_BOTS_DETACHED=1 \
    RUN_ONBOARD_AFTER_START=0 \
        bash "$stack_script" "$command"
}

bots_setup() {
    if bots_dynamic_enabled; then
        bots_dynamic_setup
        return
    fi

    log_info "Setting up 5 local OpenClaw bots..."
    mkdir -p "${LOG_DIR}"

    setup_bcn_plugin || return 1

    bcs_load_bot_ports || return 1
    if [ "${BCS_BOT_PORT_AUTO}" = "1" ]; then
        bcs_assign_bot_ports || return 1
    else
        bcs_save_bot_ports || return 1
    fi

    log_info "5 local OpenClaw bots setup complete"
}

bots_start() {
    if type -t wait_bcs_coverage_prebuild &>/dev/null; then
        wait_bcs_coverage_prebuild || return 1
    fi

    if bots_dynamic_enabled; then
        bots_dynamic_start
        return
    fi

    resolve_bcs_server_env
    mkdir -p "${LOG_DIR}"
    ensure_local_no_proxy

    local stack_script
    stack_script="$(bots_stack_script)" || return 1

    : > "${BCS_BOTS_STACK_LOG}"

    local snapshot
    snapshot="$(mktemp -t bcs-bots-session.XXXXXX 2>/dev/null || true)"
    if [ -z "$snapshot" ]; then
        log_error "Failed to create temporary session snapshot"
        return 1
    fi
    bots_capture_session_uuids "$snapshot" || return 1

    log_info "Starting 5 local OpenClaw bots..."
    if ! bots_run_stack_script start-bots >> "${BCS_BOTS_STACK_LOG}" 2>&1; then
        bots_restore_session_snapshot "$snapshot"
        bots_remove_session_snapshot "$snapshot"
        log_error "5 local OpenClaw bots failed to start; check ${BCS_BOTS_STACK_LOG}"
        diagnose_bcs_local_stack_failure "${BCS_BOTS_STACK_LOG}"
        return 1
    fi

    bcs_load_bot_ports
    if ! wait_for_bcs_local_bots_ready "${BCS_LOCAL_BOTS_READY_TIMEOUT:-120}"; then
        bots_restore_session_snapshot "$snapshot"
        bots_remove_session_snapshot "$snapshot"
        log_error "5 local OpenClaw bots did not become ready; check ${BCS_BOTS_STACK_LOG}"
        diagnose_bcs_local_stack_failure "${BCS_BOTS_STACK_LOG}"
        return 1
    fi

    if ! bots_validate_session_uuids "$snapshot"; then
        bots_restore_session_snapshot "$snapshot"
        bots_remove_session_snapshot "$snapshot"
        return 1
    fi
    bots_remove_session_snapshot "$snapshot"

    if run_bcs_local_bots_onboard_with_retry "$stack_script"; then
        log_info "5 local OpenClaw bots onboarded"
    else
        log_error "5 local OpenClaw bots onboard failed; check ${BCS_BOTS_STACK_LOG}"
        diagnose_bcs_local_stack_failure "${BCS_BOTS_STACK_LOG}"
        return 1
    fi
}

bots_stop() {
    if bots_dynamic_enabled; then
        bots_dynamic_stop || return 1
        return
    fi

    mkdir -p "${LOG_DIR}"
    bcs_load_bot_ports

    if [ -f "${BCS_BOTS_STACK_PID_FILE}" ]; then
        local stack_pid
        stack_pid="$(cat "${BCS_BOTS_STACK_PID_FILE}")" || return 1
        if [ -n "$stack_pid" ] && kill -0 "$stack_pid" 2>/dev/null; then
            log_info "Stopping old BCS local 5bot stack wrapper (PID: ${stack_pid})"
            stop_process_if_owned "$stack_pid" "${PROJECT_ROOT}" "BCS local 5bot stack wrapper" || return 1
        fi
        rm -f "${BCS_BOTS_STACK_PID_FILE}"
    fi

    log_info "Stopping 5 local OpenClaw bots..."
    bots_run_stack_script stop-bots >> "${BCS_BOTS_STACK_LOG}" 2>&1 || return 1
    log_info "5 local OpenClaw bots stopped"
}

bots_restart() {
    if bots_dynamic_enabled; then
        bots_dynamic_stop || return 1
        sleep 2
        bots_dynamic_start
        return
    fi

    bots_stop || return 1
    sleep 2
    bots_start
}

bots_clean() {
    if bots_dynamic_enabled; then
        bots_dynamic_clean
        return
    fi

    mkdir -p "${LOG_DIR}" || return 1
    bcs_load_bot_ports || return 1

    log_info "Cleaning 5 local OpenClaw bot runtime logs..."
    bots_run_stack_script clean-bots >> "${BCS_BOTS_STACK_LOG}" 2>&1 || return 1
    rm -f -- "${BCS_BOTS_STACK_PID_FILE}" || return 1
    log_info "5 local OpenClaw bot logs cleaned; profiles, sessions, and workspaces preserved"
}

bots_reset_local_state() {
    if bots_dynamic_enabled; then
        bots_dynamic_reset_preflight || return 1
        if type -t hybrid_clean_attached_claude_runtime_preflight >/dev/null; then
            hybrid_clean_attached_claude_runtime_preflight || return 1
        fi
        if type -t hybrid_clean_attached_claude_runtime >/dev/null; then
            hybrid_clean_attached_claude_runtime || return 1
        fi
        bots_dynamic_reset_delete_files
        return
    fi

    if type -t hybrid_clean_attached_claude_runtime_preflight >/dev/null; then
        hybrid_clean_attached_claude_runtime_preflight || return 1
    fi

    bots_dynamic_check_rule_profile_ownership || return 1

    local spec_name spec_profile spec_port spec_profile_dir spec_workspace_dir ws_root
    ws_root="${OPENCLAW_WORKSPACE_ROOT:-${BCS_DIR}/bcs_bots_test_dir}"
    while IFS='|' read -r spec_name spec_profile spec_port; do
        spec_profile_dir="$(bcs_bot_profile_dir "$spec_profile")"
        path_allows_recursive_deletion "$spec_profile_dir" "${spec_name} bot profile directory" || return 1
        case "${OPENCLAW_WORKSPACE_LAYOUT:-}" in
            profile) spec_workspace_dir="${ws_root}/${spec_profile}/workspace" ;;
            *) spec_workspace_dir="${ws_root}/${spec_name}/workspace" ;;
        esac
        path_allows_recursive_deletion "$spec_workspace_dir" "${spec_name} bot workspace directory" || return 1
    done < <(bots_specs)

    mkdir -p "${LOG_DIR}" || return 1
    bcs_load_bot_ports || return 1

    log_info "Resetting 5 local OpenClaw bot profiles, sessions, and workspaces..."
    bots_run_stack_script reset-bots >> "${BCS_BOTS_STACK_LOG}" 2>&1 || return 1
    rm -f -- "${BCS_BOTS_STACK_PID_FILE}" || return 1
    remove_owned_bcn_plugin_symlink || return 1
    if type -t hybrid_clean_attached_claude_runtime >/dev/null; then
        hybrid_clean_attached_claude_runtime || return 1
    fi
    log_info "5 local OpenClaw bot local state reset"
}

bots_status() {
    if bots_dynamic_enabled; then
        bots_dynamic_status
        return
    fi

    echo "  Bots:"
    local spec name profile port session_file bot_uuid probe_rc status_rc=0
    while IFS='|' read -r name profile port; do
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        bot_uuid="$(bots_session_bot_uuid "$session_file")"
        probe_rc=0
        port_is_listening "$port" || probe_rc=$?
        if [ "$probe_rc" -eq 0 ]; then
            if [ -n "$bot_uuid" ]; then
                echo "    ${name}: Running (port: ${port}, profile: ${profile}, bot_uuid: ${bot_uuid})"
            else
                echo "    ${name}: Port occupied (port: ${port}, profile: ${profile}, session: missing bot_uuid)"
            fi
        elif [ "$probe_rc" -eq 1 ]; then
            echo "    ${name}: Stopped (port: ${port}, profile: ${profile})"
        else
            echo "    ${name}: Unknown (port: ${port}, profile: ${profile}, probe exit: ${probe_rc})"
            status_rc=1
        fi
    done < <(bots_specs)
    return "$status_rc"
}

bots_ready() {
    if bots_dynamic_enabled; then
        bots_dynamic_ready
        return
    fi

    bcs_load_bot_ports
    wait_for_bcs_local_bots_ready 5
}

bots_prereqs() {
    if bots_dynamic_enabled; then
        bots_dynamic_prereqs
        return
    fi

    local has_error=false

    echo -e "${CYAN}[bots] Prerequisites${NC}"

    if check_openclaw_installed; then
        prereq_ok "openclaw: $(command -v openclaw)"
    else
        prereq_error "openclaw command not found. Run: ./singlebox/singlebox.sh install-tools"
        has_error=true
    fi

    if check_command jq; then
        prereq_ok "jq: $(command -v jq)"
    else
        prereq_error "jq not found. Install jq before starting local bots."
        has_error=true
    fi

    if check_bcs_cli_binary; then
        prereq_ok "bcs-cli: $(bcs_cli_path)"
    elif [ "${SINGLEBOX_COMMAND:-}" = "start" ] && type -t bcs_coverage_prebuild_pending &>/dev/null && bcs_coverage_prebuild_pending; then
        prereq_ok "bcs-cli: deferred until BCS coverage prebuild completes ($(bcs_cli_path))"
    else
        prereq_error "bcs-cli not found. Run: $(singlebox_cmd setup bcs)"
        has_error=true
    fi

    if [ "$(bcn_plugin_mode)" = "source" ]; then
        if check_node_available; then
            prereq_ok "node: $(node --version 2>&1)"
        else
            prereq_error "Node.js >= 22 not found (required to build BCN plugin in source mode). Install: brew install node@22 (macOS)"
            has_error=true
        fi

        if check_command npm; then
            prereq_ok "npm: $(npm --version 2>&1)"
        else
            prereq_error "npm not found (required to build BCN plugin in source mode). Install Node.js 22+ with npm."
            has_error=true
        fi
    else
        prereq_ok "BCN plugin mode: npm (source build not required)"
    fi

    local stack_script="${BCS_DIR}/scripts/start_bcs_bots.sh"
    if [ -x "$stack_script" ]; then
        prereq_ok "5bot script: ${stack_script}"
    else
        prereq_error "5bot stack script not executable: ${stack_script}"
        has_error=true
    fi

    if [ "$has_error" = true ]; then
        return 1
    fi
    return 0
}

bots_help() {
    echo "bots - 5 local OpenClaw bot gateways, or N bots from --profile-dir <dir>"
}
