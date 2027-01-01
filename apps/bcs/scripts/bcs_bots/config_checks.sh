# shellcheck shell=bash
# Sourced by ../start_bcs_bots.sh: bot config/runtime matching and bot port assignment.

# Only a missing session is a first start. Never silently overwrite a corrupt
# or mismatched existing session and register a duplicate identity in BCS.
check_existing_bot_session() {
    local profile="$1" session_file
    session_file="$(bcs_session_file_for "$profile")"
    if [ -e "$session_file" ] || [ -L "$session_file" ]; then
        if [ ! -f "$session_file" ] || ! _session_has_local_token "$session_file"; then
            fail "Cannot resume profile $profile: unusable session at $session_file. Refusing to overwrite it."
            fail "Inspect $session_file or run $(bot_reset_hint) to reset this stack's local identities."
            return 1
        fi
    fi
}

config_has_bcs_core_tools() {
    local config_file="$1"
    [ -f "$config_file" ] || return 1
    for tool in bcs_route bcs_assign_task bcs_task_status bcs_cancel_task bcs_task_complete; do
        if ! grep -q "\"${tool}\"" "$config_file"; then
            return 1
        fi
    done
}

config_model_matches_local() {
    local config_file="$1"
    local expected_models="${OPENCLAW_MODELS_JSON:-null}"
    local expected_fields="${OPENCLAW_AGENT_MODEL_FIELDS_JSON:-}"
    [ -n "$expected_fields" ] || expected_fields='{}'

    [ -f "$config_file" ] || return 1
    jq -e \
        --argjson expected_models "${expected_models:-null}" \
        --argjson expected_fields "$expected_fields" \
        '
          (.agents.defaults // {}) as $defaults
          | (
              if $expected_models == null then
                (.models? == null)
              else
                .models == $expected_models
              end
            )
          and (($defaults.model // null) == ($expected_fields.model // null))
          and (($defaults.models // null) == ($expected_fields.models // null))
          and (($defaults.imageModel // null) == ($expected_fields.imageModel // null))
        ' "$config_file" >/dev/null 2>&1
}

bot_config_base_matches_local() {
    local bot_id="$1"
    local profile="$2"
    local port="$3"
    local profile_source="${4:-$profile}"
    local profile_dir
    local workspace_dir
    local config_file

    profile_dir="$(profile_dir_for "$profile")"
    workspace_dir="$(workspace_dir_for "$bot_id" "$profile" "$profile_source")"
    config_file="$profile_dir/openclaw.json"

    [ -d "$profile_dir" ] || return 1
    [ -d "$workspace_dir" ] || return 1
    [ -f "$config_file" ] || return 1

    jq -e \
        --arg bcs_url "$BCS_URL" \
        --arg bot_id "$bot_id" \
        --arg workspace "$workspace_dir" \
        --argjson port "$port" \
        '
          .channels.bcs.enabled == true
          and .channels.bcs.bcsUrl == $bcs_url
          and .agents.defaults.workspace == $workspace
          and .gateway.port == $port
          and .gateway.mode == "local"
        ' "$config_file" >/dev/null 2>&1
}

bot_config_plugin_matches_local() {
    local profile="$1"
    local config_file

    config_file="$(profile_dir_for "$profile")/openclaw.json"

    jq -e \
        --arg plugin_path "$BCN_PLUGIN_LOAD_DIR" \
        '
          ((.plugins.load.paths // []) | index($plugin_path) != null)
        ' "$config_file" >/dev/null 2>&1
}

bot_config_identity_matches_local() {
    local profile="$1"
    local config_file
    local session_bot_uuid

    config_file="$(profile_dir_for "$profile")/openclaw.json"
    session_bot_uuid="$(session_bot_uuid_for "$profile")"

    jq -e \
        --arg session_bot_uuid "$session_bot_uuid" \
        '
          if $session_bot_uuid == "" then
            (.channels.bcs | has("botId") | not)
            or .channels.bcs.botId == null
            or .channels.bcs.botId == ""
          else
            .channels.bcs.botId == $session_bot_uuid
          end
        ' "$config_file" >/dev/null 2>&1
}

bot_config_matches_local() {
    local bot_id="$1"
    local profile="$2"
    local port="$3"
    local profile_source="${4:-$profile}"

    bot_config_base_matches_local "$bot_id" "$profile" "$port" "$profile_source" || return 1
    bot_config_plugin_matches_local "$profile" || return 1
    bot_config_identity_matches_local "$profile"
}

bot_runtime_matches_local() {
    local bot_id="$1"
    local profile="$2"
    local port="$3"
    local profile_source="${4:-$profile}"

    health_ready "$port" || return 1
    bot_config_matches_local "$bot_id" "$profile" "$port" "$profile_source"
}

load_bot_ports() {
    [ -f "$BCS_BOT_PORTS_FILE" ] || return 0

    local key value
    while IFS='=' read -r key value; do
        case "$key" in
            BOT1_PORT|BOT2_PORT|BOT3_PORT|BOT4_PORT|BOT5_PORT)
                case "$value" in
                    ''|*[!0-9]*) ;;
                    *) eval "$key=$value" ;;
                esac
                ;;
        esac
    done < "$BCS_BOT_PORTS_FILE"
}

save_bot_ports() {
    mkdir -p "$(dirname "$BCS_BOT_PORTS_FILE")"
    {
        echo "BOT1_PORT=$BOT1_PORT"
        echo "BOT2_PORT=$BOT2_PORT"
        echo "BOT3_PORT=$BOT3_PORT"
        echo "BOT4_PORT=$BOT4_PORT"
        echo "BOT5_PORT=$BOT5_PORT"
    } > "$BCS_BOT_PORTS_FILE"
}

assign_bot_ports() {
    [ "$BCS_BOT_PORT_AUTO" = "1" ] || return 0
    if ! command -v lsof >/dev/null 2>&1; then
        fail "lsof is required for BCS_BOT_PORT_AUTO=1 port assignment"
        return 1
    fi

    _ASSIGNED_BOT_PORTS=""
    local spec var label bot_id profile profile_source preferred port probe_rc
    for spec in \
        "BOT1_PORT|$BOT1_ID|$BOT1_ID|$BOT1_PROFILE|$BOT1_PROFILE_SOURCE" \
        "BOT2_PORT|$BOT2_ID|$BOT2_ID|$BOT2_PROFILE|$BOT2_PROFILE_SOURCE" \
        "BOT3_PORT|$BOT3_ID|$BOT3_ID|$BOT3_PROFILE|$BOT3_PROFILE_SOURCE" \
        "BOT4_PORT|$BOT4_ID|$BOT4_ID|$BOT4_PROFILE|$BOT4_PROFILE_SOURCE" \
        "BOT5_PORT|$BOT5_ID|$BOT5_ID|$BOT5_PROFILE|$BOT5_PROFILE_SOURCE"; do
        IFS='|' read -r var label bot_id profile profile_source <<< "$spec"
        eval "preferred=\${$var}"
        case "$preferred" in
            ''|*[!0-9]*)
                fail "Invalid preferred port for $label: $preferred"
                return 1
                ;;
        esac
        if [ "$preferred" -lt 1 ] || [ "$preferred" -gt 65535 ]; then
            fail "Preferred port for $label is out of range (1..65535): $preferred"
            return 1
        fi
        port="$preferred"
        probe_rc=1

        while :; do
            if [ "$port" -gt 65535 ]; then
                fail "No available port found for $label starting at $preferred (exceeded 65535)"
                return 1
            fi
            if port_already_assigned "$port"; then
                port=$((port + 1))
                continue
            fi
            probe_rc=0
            port_is_occupied "$port" || probe_rc=$?
            if [ "$probe_rc" -eq 1 ]; then
                break
            elif [ "$probe_rc" -eq 0 ]; then
                if bot_runtime_matches_local "$bot_id" "$profile" "$port" "$profile_source"; then
                    break
                fi
                port=$((port + 1))
            else
                fail "Aborting automatic port assignment for $label: port $port probe failed (exit=$probe_rc)"
                return 1
            fi
        done

        if [ "$port" != "$preferred" ]; then
            warn "$label port $preferred is in use; using $port because BCS_BOT_PORT_AUTO=1"
        elif [ "$probe_rc" -eq 0 ]; then
            info "$label port $port already has matching local OpenClaw runtime; keeping it"
        fi

        eval "$var=$port"
        _ASSIGNED_BOT_PORTS="${_ASSIGNED_BOT_PORTS} ${port}"
    done

    save_bot_ports
}
