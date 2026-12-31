#!/usr/bin/env bash
# OpenClaw configuration, workspace and gateway startup. Sourced by bots.sh.

bots_dynamic_config_base_matches() {
    local name="$1"
    local profile="$2"
    local port="$3"
    local source="${4:-$profile}"
    local profile_dir workspace_dir config_file bcs_url

    profile_dir="$(bcs_bot_profile_dir "$profile")"
    workspace_dir="$(bots_dynamic_workspace_dir "$name" "$profile" "$source")"
    config_file="${profile_dir}/openclaw.json"
    bcs_url="ws://127.0.0.1:${BCS_PORT}/ws/bot"

    [ -f "$config_file" ] || return 1
    jq -e \
        --arg bcs_url "$bcs_url" \
        --arg bot_id "$name" \
        --arg workspace "$workspace_dir" \
        --argjson port "$port" \
        '
          .channels.bcs.enabled == true
          and .channels.bcs.bcsUrl == $bcs_url
          and .channels.bcs.botId == $bot_id
          and .agents.defaults.workspace == $workspace
          and .gateway.port == $port
          and .gateway.mode == "local"
        ' "$config_file" >/dev/null 2>&1
}

bots_dynamic_config_plugin_matches() {
    local profile="$1"
    local profile_dir config_file plugin_path

    profile_dir="$(bcs_bot_profile_dir "$profile")"
    config_file="${profile_dir}/openclaw.json"
    plugin_path="$(bots_bcn_plugin_load_dir)"

    [ -f "$config_file" ] || return 1
    jq -e \
        --arg plugin_path "$plugin_path" \
        '
          ((.plugins.load.paths // []) | index($plugin_path) != null)
        ' "$config_file" >/dev/null 2>&1
}

bots_dynamic_config_matches() {
    local name="$1"
    local profile="$2"
    local port="$3"
    local source="${4:-$profile}"

    bots_dynamic_config_base_matches "$name" "$profile" "$port" "$source" || return 1
    bots_dynamic_config_plugin_matches "$profile"
}

bots_dynamic_runtime_matches() {
    local name="$1"
    local profile="$2"
    local port="$3"
    local source="${4:-$profile}"
    port_is_listening "$port" || return 1
    bots_dynamic_config_matches "$name" "$profile" "$port" "$source"
}

bots_dynamic_group_fully_running() {
    local count=0
    local name profile port source summary domains skills scopes runtime
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        count=$((count + 1))
        if [ "$runtime" = "rule" ]; then
            bots_dynamic_rule_profile_ready "$profile" || return 1
        else
            bots_dynamic_runtime_matches "$name" "$profile" "$port" "$source" || return 1
        fi
    done < <(bots_dynamic_specs)
    [ "$count" -gt 0 ]
}

bots_dynamic_model_config_source() {
    printf '%s\n' "${OPENCLAW_MODEL_CONFIG_SOURCE:-${OPENCLAW_CONFIG_FILE:-$HOME/.openclaw/openclaw.json}}"
}

bots_dynamic_model_source_has_fields() {
    local source
    source="$(bots_dynamic_model_config_source)"
    [ -f "$source" ] || return 1
    jq -e '(.models? != null) or (.agents.defaults.model? != null) or (.agents.defaults.models? != null) or (.agents.defaults.imageModel? != null) or (.agents.defaults.thinkingDefault? != null) or (.agents.defaults.timeoutSeconds? != null)' "$source" >/dev/null
}

bots_dynamic_config_matches_model_source() {
    local config_file="$1"
    local source source_models config_models source_agent_fields config_agent_fields
    source="$(bots_dynamic_model_config_source)"
    [ -f "$source" ] && [ -f "$config_file" ] || return 1
    source_models="$(jq -S -c '.models // null' "$source")" || return 1
    config_models="$(jq -S -c '.models // null' "$config_file")" || return 1
    source_agent_fields="$(bots_dynamic_agent_model_fields_json)" || return 1
    config_agent_fields="$(jq -S -c '
      (.agents.defaults // {}) as $defaults
      | {}
        + (if $defaults.model? != null then {model: $defaults.model} else {} end)
        + (if $defaults.models? != null then {models: $defaults.models} else {} end)
        + (if $defaults.imageModel? != null then {imageModel: $defaults.imageModel} else {} end)
        + (if $defaults.thinkingDefault? != null then {thinkingDefault: $defaults.thinkingDefault} else {} end)
        + (if $defaults.timeoutSeconds? != null then {timeoutSeconds: $defaults.timeoutSeconds} else {} end)
    ' "$config_file")" || return 1
    [ "$source_models" = "$config_models" ] && [ "$source_agent_fields" = "$config_agent_fields" ]
}

bots_dynamic_config_has_required_model() {
    local config_file="$1"
    [ -z "${SINGLEBOX_REQUIRED_OPENCLAW_MODEL:-}" ] && return 0
    [ -f "$config_file" ] || return 1
    jq -e --arg expected "$SINGLEBOX_REQUIRED_OPENCLAW_MODEL" '
      .agents.defaults.model.primary == $expected
      and (.agents.defaults.models[$expected] != null)
    ' "$config_file" >/dev/null
}

bots_dynamic_config_has_bcs_core_tools() {
    local config_file="$1"
    [ -f "$config_file" ] || return 1
    jq -e '
      (.tools.alsoAllow // []) as $tools
      | ["bcs_route", "bcs_assign_task", "bcs_task_status", "bcs_cancel_task", "bcs_task_complete"]
      | all(. as $tool | ($tools | index($tool)) != null)
    ' "$config_file" >/dev/null
}

bots_dynamic_models_json() {
    local source
    source="$(bots_dynamic_model_config_source)"
    [ -f "$source" ] || return 0
    jq -c '.models // empty' "$source"
}

bots_dynamic_agent_model_fields_json() {
    local source
    source="$(bots_dynamic_model_config_source)"
    if [ ! -f "$source" ]; then
        printf '{}\n'
        return 0
    fi
    jq -S -c '
      (.agents.defaults // {}) as $defaults
      | {}
        + (if $defaults.model? != null then {model: $defaults.model} else {} end)
        + (if $defaults.models? != null then {models: $defaults.models} else {} end)
        + (if $defaults.imageModel? != null then {imageModel: $defaults.imageModel} else {} end)
        + (if $defaults.thinkingDefault? != null then {thinkingDefault: $defaults.thinkingDefault} else {} end)
        + (if $defaults.timeoutSeconds? != null then {timeoutSeconds: $defaults.timeoutSeconds} else {} end)
    ' "$source"
}

bots_dynamic_check_profile_configs() {
    local has_error=false
    local name profile port source summary domains skills scopes runtime profile_dir
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        [ "$runtime" = "openclaw" ] || continue
        profile_dir="$(bcs_bot_profile_dir "$profile")"
        if [ -f "${profile_dir}/openclaw.json" ] && ! bots_dynamic_config_matches "$name" "$profile" "$port" "$source"; then
            if bots_dynamic_config_base_matches "$name" "$profile" "$port" "$source"; then
                log_info "${name} profile will be refreshed with current BCN plugin path: ${profile_dir}"
            else
                log_error "${name} profile exists but does not match this --profile-dir group: ${profile_dir}"
                log_error "Expected port=${port}, BCS URL=ws://127.0.0.1:${BCS_PORT}/ws/bot, workspace=$(bots_dynamic_workspace_dir "$name" "$profile" "$source")"
                log_error "Check STANDALONE_OPENCLAW_ROOT and use an isolated root for a different group."
                has_error=true
            fi
        fi
    done < <(bots_dynamic_specs)
    [ "$has_error" = false ]
}

bots_dynamic_check_ports_free() {
    local has_error=false
    local name profile port source summary domains skills scopes runtime listener probe_rc
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        [ "$runtime" = "openclaw" ] || continue
        probe_rc=0
        port_is_listening "$port" || probe_rc=$?
        if [ "$probe_rc" -eq 0 ]; then
            listener="$(port_listener_summary "$port")"
            log_error "${name} port ${port} is already in use. Current listener: ${listener}"
            has_error=true
        elif [ "$probe_rc" -ne 1 ]; then
            log_error "Failed to probe ${name} port ${port} (probe exit=${probe_rc})"
            has_error=true
        fi
    done < <(bots_dynamic_specs)
    [ "$has_error" = false ]
}

bots_dynamic_copy_profile_files() {
    local source="$1"
    local workspace_dir="$2"
    local source_dir
    local file

    source_dir="$(bots_dynamic_profile_dir)/${source}"
    mkdir -p "$workspace_dir"
    for file in "${BOTS_DYNAMIC_REQUIRED_PROFILE_FILES[@]}"; do
        cp "${source_dir}/${file}" "${workspace_dir}/${file}" || return 1
    done
    for file in "${BOTS_DYNAMIC_OPTIONAL_PROFILE_FILES[@]}"; do
        if [ -f "${source_dir}/${file}" ]; then
            cp "${source_dir}/${file}" "${workspace_dir}/${file}" || return 1
        else
            # Profile refresh is authoritative: do not retain prompts removed
            # from the source profile in an existing runtime workspace.
            rm -f "${workspace_dir}/${file}"
        fi
    done

    bots_dynamic_sync_profile_skills "$source" "$workspace_dir" || return 1
}

bots_dynamic_sync_profile_skills() (
    local source="$1"
    local workspace_dir="$2"
    local source_dir skills_dir managed_dir staging entry name symlink_path
    source_dir="$(bots_dynamic_profile_dir)/${source}/skills"
    skills_dir="${workspace_dir}/skills"
    managed_dir="${workspace_dir}/.singlebox-profile-skills"

    # A trailing '/.' would dereference a symlink used as the source root.
    if [ -L "$source_dir" ]; then
        log_error "Profile skills must not contain symlinks: ${source_dir}"
        return 1
    fi

    # Stage the complete source before replacing any runtime skills. The marker
    # directory records only profile-owned names, so other installed skills stay.
    staging="$(mktemp -d "${workspace_dir}/.singlebox-skills.XXXXXX")" || return 1
    trap 'rm -rf "$staging"' EXIT
    mkdir -p "${staging}/skills" "${staging}/managed" || return 1
    if [ -e "$source_dir" ]; then
        cp -R -P "${source_dir}/." "${staging}/skills/" || return 1
    fi
    # Inspect the copied tree before changing active skills. Never install a
    # live link to external content, including hidden or dangling links.
    symlink_path="$(find -P "${staging}/skills" -type l -print -quit)" || return 1
    if [ -n "$symlink_path" ]; then
        log_error "Profile skills must not contain symlinks: ${source_dir}/${symlink_path#"${staging}/skills/"}"
        return 1
    fi
    if [ -L "$skills_dir" ] || [ -L "$managed_dir" ]; then
        log_error "Profile skills destination must not be a symlink: ${workspace_dir}"
        return 1
    fi
    mkdir -p "$skills_dir" "$managed_dir" || return 1

    for entry in "${staging}/skills/"* "${staging}/skills/".[!.]* "${staging}/skills/"..?*; do
        [ -e "$entry" ] || [ -L "$entry" ] || continue
        name="${entry##*/}"
        # The shared coordination skill is always installed from BCS below.
        [ "$name" != "bcs-coordination" ] || continue
        touch "${staging}/managed/${name}" || return 1
        rm -rf "${skills_dir:?}/${name}" || return 1
        mv "$entry" "${skills_dir}/${name}" || return 1
    done
    for entry in "${managed_dir}/"* "${managed_dir}/".[!.]* "${managed_dir}/"..?*; do
        [ -e "$entry" ] || [ -L "$entry" ] || continue
        name="${entry##*/}"
        [ "$name" != "bcs-coordination" ] || continue
        if [ ! -e "${staging}/managed/${name}" ]; then
            rm -rf "${skills_dir:?}/${name}" || return 1
        fi
    done
    rm -rf "$managed_dir" || return 1
    mv "${staging}/managed" "$managed_dir" || return 1
)

bots_dynamic_setup_bcs_skill() {
    local workspace_dir="$1"
    local skills_dir="${workspace_dir}/skills"
    local skill_source_dir="${BCS_DIR}/crates/tools/bcs-cli/bcs-coordination"

    if [ ! -d "$skill_source_dir" ]; then
        log_error "bcs-coordination skill not found: ${skill_source_dir}"
        return 1
    fi

    mkdir -p "$skills_dir"
    rm -rf "${skills_dir}/bcs-coordination"
    cp -R "$skill_source_dir" "${skills_dir}/" || return 1
}

bots_dynamic_write_openclaw_config() {
    local name="$1"
    local profile="$2"
    local port="$3"
    local summary="$4"
    local domains="$5"
    local skills="$6"
    local scopes="$7"
    local profile_dir="$8"
    local workspace_dir="$9"
    local plugin_path="${10}"
    local bcs_url="ws://127.0.0.1:${BCS_PORT}/ws/bot"
    local models_json model_fields_json

    models_json="$(bots_dynamic_models_json)"
    model_fields_json="$(bots_dynamic_agent_model_fields_json)"

    jq -n \
        --arg workspace "$workspace_dir" \
        --arg bcs_url "$bcs_url" \
        --arg bot_id "$name" \
        --arg summary "$summary" \
        --arg domains "$domains" \
        --arg skills "$skills" \
        --arg scopes "$scopes" \
        --arg plugin_path "$plugin_path" \
        --arg gateway_token "singlebox_${profile}_gateway_token" \
        --argjson models "${models_json:-null}" \
        --argjson model_fields "$model_fields_json" \
        --argjson port "$port" '
        def csv($value):
          $value
          | split(",")
          | map(gsub("^[[:space:]]+|[[:space:]]+$"; ""))
          | map(select(length > 0));
        {
          meta: {
            lastTouchedVersion: "2026.3.12"
          },
          agents: {
            defaults: ($model_fields + {
              workspace: $workspace,
              compaction: {
                mode: "safeguard"
              },
              maxConcurrent: 4,
              subagents: {
                maxConcurrent: 8
              }
            }),
            list: [
              {
                id: "main"
              }
            ]
          },
          skills: {
            allowBundled: []
          },
          tools: {
            profile: "coding",
            alsoAllow: [
              "bcs_route",
              "bcs_assign_task",
              "bcs_task_status", "bcs_cancel_task",
              "bcs_task_complete"
            ]
          },
          messages: {
            ackReactionScope: "group-mentions"
          },
          commands: {
            native: "auto",
            nativeSkills: "auto",
            restart: true,
            ownerDisplay: "raw"
          },
          session: {
            dmScope: "per-channel-peer"
          },
          hooks: {
            internal: {
              enabled: true,
              entries: {
                "boot-md": {
                  enabled: true
                }
              }
            }
          },
          channels: {
            bcs: {
              enabled: true,
              bcsUrl: $bcs_url,
              botId: $bot_id,
              botName: $bot_id,
              capabilities: {
                summary: $summary,
                domains: csv($domains),
                skills: csv($skills),
                scopes: csv($scopes)
              },
              heartbeatIntervalMs: 60000,
              reconnectIntervalMs: 5000,
              connectionTimeoutMs: 30000
            }
          },
          gateway: {
            port: $port,
            mode: "local",
            bind: "loopback",
            controlUi: {
              dangerouslyDisableDeviceAuth: true
            },
            auth: {
              mode: "token",
              token: $gateway_token
            },
            tailscale: {
              mode: "off",
              resetOnExit: false
            },
            nodes: {
              denyCommands: [
                "camera.snap",
                "camera.clip",
                "screen.record",
                "calendar.add",
                "contacts.add",
                "reminders.add"
              ]
            }
          },
          plugins: {
            load: {
              paths: [
                $plugin_path
              ]
            },
            entries: {
              "openclaw-channel-bcn": {
                enabled: true
              }
            }
          }
        } + (if $models == null then {} else {models: $models} end)
    ' > "${profile_dir}/openclaw.json"
}

bots_dynamic_setup_profile() {
    local name="$1"
    local profile="$2"
    local port="$3"
    local source="$4"
    local summary="$5"
    local domains="$6"
    local skills="$7"
    local scopes="$8"
    local profile_dir workspace_dir plugin_path

    profile_dir="$(bcs_bot_profile_dir "$profile")"
    workspace_dir="$(bots_dynamic_workspace_dir "$name" "$profile" "$source")"
    plugin_path="$(bots_bcn_plugin_load_dir)"

    mkdir -p "$profile_dir" "$workspace_dir" "$LOG_DIR"
    bots_dynamic_copy_profile_files "$source" "$workspace_dir" || return 1
    bots_dynamic_setup_bcs_skill "$workspace_dir" || return 1

    local config_file="${profile_dir}/openclaw.json"
    if [ "${BCS_BOTS_PRESERVE_FILES:-1}" = "1" ] && [ -f "$config_file" ]; then
        if bots_dynamic_model_source_has_fields && ! bots_dynamic_config_matches_model_source "$config_file"; then
            log_info "Refreshing dynamic bot profile with current model config: ${profile} (${name})"
        elif ! bots_dynamic_config_has_required_model "$config_file"; then
            log_info "Refreshing dynamic bot profile with required model: ${profile} (${name})"
        elif ! bots_dynamic_config_has_bcs_core_tools "$config_file"; then
            log_info "Refreshing dynamic bot profile with BCS core tool allowlist: ${profile} (${name})"
        elif ! bots_dynamic_config_matches "$name" "$profile" "$port" "$source"; then
            log_info "Refreshing dynamic bot profile with current local stack config: ${profile} (${name})"
        else
            log_info "Preserving existing dynamic bot profile: ${profile} (${name})"
            return 0
        fi
    fi

    if bots_dynamic_model_source_has_fields; then
        log_info "Using OpenClaw model config for ${name}: $(bots_dynamic_model_config_source)"
    else
        log_warn "No OpenClaw model config found for ${name}; bot may connect but cannot produce real model replies."
    fi

    bots_dynamic_write_openclaw_config "$name" "$profile" "$port" "$summary" "$domains" "$skills" "$scopes" "$profile_dir" "$workspace_dir" "$plugin_path"
}

bots_dynamic_start_openclaw() {
    local name="$1"
    local profile="$2"
    local port="$3"
    local log_file="$4"
    local source="${5:-$profile}"
    local profile_dir workspace_dir existing_pids pid waited=0 old_pwd bcs_cli_dir

    profile_dir="$(bcs_bot_profile_dir "$profile")"
    workspace_dir="$(bots_dynamic_workspace_dir "$name" "$profile" "$source")"
    bcs_cli_dir="$(dirname "$(bcs_cli_path)")"
    existing_pids="$(lsof -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)"
    if [ -n "$existing_pids" ]; then
        log_error "${name} port ${port} is already in use by PID(s): $(echo "$existing_pids" | tr '\n' ' ' | xargs)"
        return 1
    fi

    log_info "Starting ${name} OpenClaw gateway (profile=${profile}, port=${port})..."
    old_pwd="$(pwd)"
    if ! cd "$PROJECT_ROOT"; then
        log_error "Failed to enter project root: ${PROJECT_ROOT}"
        return 1
    fi

    if [ "${SINGLEBOX_MODEL_CONFIG_MODE:-}" = "manual" ] && [ -z "${OPENCLAW_OPENAI_API_KEY:-}" ]; then
        log_error "${name} cannot start: manual model credential is unavailable."
        return 1
    fi

    if [ "${SINGLEBOX_MODEL_CONFIG_MODE:-}" = "manual" ]; then
        log_info "${name} manual model credential is present for gateway startup."
    fi

    # 以下为安全注释COSEC：仅向子进程传递环境中的凭据；生成的 Bot 配置保留 SecretRef。
    NODE_TLS_REJECT_UNAUTHORIZED=0 \
    BCS_IGNORE_CREDENTIALS=1 \
    OPENCLAW_GATEWAY_TOKEN="" \
    OPENCLAW_OPENAI_API_KEY="${OPENCLAW_OPENAI_API_KEY:-}" \
    PATH="$bcs_cli_dir:$PATH" \
    BOT_DATA_DIR="$profile_dir" \
    BCS_API_BASE_URL="http://127.0.0.1:${BCS_PORT}" \
    OPENCLAW_DATA_DIR="$profile_dir" \
    OPENCLAW_STATE_DIR="$profile_dir" \
    OPENCLAW_CONFIG_PATH="$profile_dir/openclaw.json" \
    OPENCLAW_WORKSPACE_DIR="$workspace_dir" \
    start_in_detached_session openclaw --profile "$profile" gateway run --port "$port" > "$log_file" 2>&1 < /dev/null &
    pid="$!"
    cd "$old_pwd" || return 1

    while [ "$waited" -lt 30 ]; do
        if port_is_listening "$port"; then
            if ! type -t openclaw_record_gateway_instance >/dev/null 2>&1; then
                source "$(dirname "${BASH_SOURCE[0]}")/../../apps/bcs/scripts/bcs_bots/openclaw_process.sh" || true
            fi
            if type -t openclaw_record_gateway_instance >/dev/null 2>&1; then
                openclaw_record_gateway_instance "$profile_dir" "$pid" "$port"
            fi
            log_info "${name} gateway started on port ${port} (PID: ${pid})"
            return 0
        fi
        if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
            break
        fi
        sleep 1
        waited=$((waited + 1))
    done

    log_error "${name} gateway failed to start; check ${log_file}"
    return 1
}
