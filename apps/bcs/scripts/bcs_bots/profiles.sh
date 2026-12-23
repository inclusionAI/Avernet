# shellcheck shell=bash
# Sourced by ../start_bcs_bots.sh: bot profile and workspace setup.

copy_business_skill() {
    local bot_skills_dir="$1"
    local skill_name="$2"

    # Try to find skill in project skills directory
    local skill_src=""

    # Exact match
    if [ -d "$PROJECT_ROOT/skills/$skill_name" ]; then
        skill_src="$PROJECT_ROOT/skills/$skill_name"
    else
        # Try to find by prefix match (e.g., "pmo-summary(3)" for "pmo-summary")
        for dir in "$PROJECT_ROOT/skills"/*/; do
            local dirname=$(basename "$dir")
            if [[ "$dirname" == "$skill_name"* ]]; then
                skill_src="$dir"
                break
            fi
        done
    fi

    if [ -n "$skill_src" ] && [ -d "$skill_src" ]; then
        local dest_dir="$bot_skills_dir/$skill_name"
        mkdir -p "$dest_dir"
        cp -r "$skill_src"/* "$dest_dir/"
        pass "Copied skill: $skill_name"
    else
        warn "Skill not found: $skill_name (will create placeholder)"
        # Create placeholder SKILL.md
        local placeholder_dir="$bot_skills_dir/$skill_name"
        mkdir -p "$placeholder_dir"
        cat > "$placeholder_dir/SKILL.md" << EOF
---
name: $skill_name
description: "Skill placeholder - TODO: implement"
---

# $skill_name

**Status**: Placeholder - needs implementation

This skill is registered in BCS capabilities but the SKILL.md file is not yet implemented.
EOF
    fi
}

copy_bot_profile_files() {
    local profile_source="$1"
    local workspace_dir="$2"
    local source_dir="$FIVE_BOTS_PROFILE_DIR/$profile_source"
    local file

    if [ ! -d "$source_dir" ]; then
        fail "5bot profile source not found: $source_dir"
        return 1
    fi

    for file in "${BOT_PROFILE_FILES[@]}"; do
        if [ ! -f "$source_dir/$file" ]; then
            fail "5bot profile file missing: $source_dir/$file"
            return 1
        fi
    done

    for file in "${BOT_PROFILE_FILES[@]}"; do
        # Templates bootstrap a workspace; in particular, MEMORY.md can change at runtime.
        if [ -e "$workspace_dir/$file" ] || [ -L "$workspace_dir/$file" ]; then continue; fi
        cp "$source_dir/$file" "$workspace_dir/$file"
    done

    pass "Initialized 5bot profile: $profile_source -> $workspace_dir"
}

setup_bcs_coordination_skill() {
    local workspace_dir="$1"
    local skills_dir="$workspace_dir/skills"
    local skill_source_dir="$PROJECT_ROOT/crates/tools/bcs-cli/bcs-coordination"

    if [ ! -d "$skill_source_dir" ]; then
        fail "bcs-coordination skill not found: $skill_source_dir"
        return 1
    fi

    local dest="$skills_dir/bcs-coordination" entry
    [ ! -L "$dest" ] || return 0
    mkdir -p "$dest" || return 1
    # Bootstrap missing assets without replacing resident files or directories.
    for entry in "$skill_source_dir"/*; do
        [ -e "$entry" ] || continue
        if [ -e "$dest/${entry##*/}" ] || [ -L "$dest/${entry##*/}" ]; then continue; fi
        cp -R "$entry" "$dest/" || return 1
    done
}

# ============================================================================
# Setup OpenClaw Profile Directory
# ============================================================================

setup_profile_dir() {
    local bot_id="$1"
    local profile="$2"
    local port="$3"
    local summary="$4"
    local domains="$5"
    local skills="$6"
    local scopes="$7"
    local soul="$8"
    local rules="$9"
    local memory="${10}"
    local gateway_token="${11}"
    local business_skills="${12:-}"  # Comma-separated list of business skill names
    local profile_source="${13:-$profile}"

    local profile_dir
    profile_dir="$(profile_dir_for "$profile")"
    local workspace_dir
    workspace_dir="$(workspace_dir_for "$bot_id" "$profile" "$profile_source")"
    local skills_dir="$workspace_dir/skills"

    mkdir -p "$profile_dir" "$workspace_dir" "$LOG_DIR" "$skills_dir"
    copy_bot_profile_files "$profile_source" "$workspace_dir"
    setup_bcs_coordination_skill "$workspace_dir" || return 1

    local config_file="$profile_dir/openclaw.json"
    if [ -f "$config_file" ]; then
        if config_has_bcs_core_tools "$config_file" && bot_config_matches_local "$bot_id" "$profile" "$port" "$profile_source" && config_model_matches_local "$config_file"; then
            info "Preserving existing profile directory: $profile ($bot_id)"
            return 0
        fi
        info "Refreshing existing profile config with current BCS/model settings: $profile ($bot_id)"
    fi

    # Copy business skills if specified
    if [ -n "$business_skills" ]; then
        IFS=',' read -ra skill_array <<< "$business_skills"
        for skill_name in "${skill_array[@]}"; do
            skill_name=$(echo "$skill_name" | xargs)  # Trim whitespace
            if [ -n "$skill_name" ]; then
                copy_business_skill "$skills_dir" "$skill_name"
            fi
        done
    fi

    local models_block=""
    if [ -n "$OPENCLAW_MODELS_JSON" ]; then
        models_block="  \"models\": $OPENCLAW_MODELS_JSON,"
    fi
    local agent_defaults_json
    agent_defaults_json="$(build_agent_defaults_json "$workspace_dir")"
    local session_bot_uuid
    local bot_id_config_line=""
    session_bot_uuid="$(session_bot_uuid_for "$profile")"
    if [ -n "$session_bot_uuid" ]; then
        bot_id_config_line="      \"botId\": $(jq -cn --arg bot_id "$session_bot_uuid" '$bot_id'),"
    fi

    # Create openclaw.json config. It may contain model API keys, so keep it
    # readable only by the current user.
    (
        umask 077
        cat > "$config_file" << EOF
{
  "meta": {
    "lastTouchedVersion": "2026.3.12"
  },
${models_block}
  "agents": {
    "defaults": $agent_defaults_json,
    "list": [
      {
        "id": "main"
      }
    ]
  },
  "skills": {
    "allowBundled": []
  },
  "tools": {
    "profile": "coding",
    "alsoAllow": [
      "bcs_route",
      "bcs_assign_task", "bcs_task_status", "bcs_cancel_task",
      "bcs_task_complete"
    ]
  },
  "messages": {
    "ackReactionScope": "group-mentions",
    "groupChat": {
      "visibleReplies": "automatic"
    }
  },
  "commands": {
    "native": "auto",
    "nativeSkills": "auto",
    "restart": true,
    "ownerDisplay": "raw"
  },
  "session": {
    "dmScope": "per-channel-peer"
  },
  "hooks": {
    "internal": {
      "enabled": true,
      "entries": {
        "boot-md": {
          "enabled": true
        }
      }
    }
  },
  "channels": {
    "bcs": {
      "enabled": true,
      "bcsUrl": "$BCS_URL",
${bot_id_config_line}
      "botName": "$bot_id",
      "capabilities": {
        "summary": "$summary",
        "domains": [$(echo "$domains" | sed 's/,/","/g' | sed 's/^/"/;s/$/"/')],
        "skills": [$(echo "$skills" | sed 's/,/","/g' | sed 's/^/"/;s/$/"/')],
        "scopes": [$(echo "$scopes" | sed 's/,/","/g' | sed 's/^/"/;s/$/"/')]
      },
      "heartbeatIntervalMs": 60000,
      "reconnectIntervalMs": 5000,
      "connectionTimeoutMs": 30000
    }
  },
  "gateway": {
    "port": $port,
    "mode": "local",
    "bind": "loopback",
    "controlUi": {
      "dangerouslyDisableDeviceAuth": true
    },
    "auth": {
      "mode": "token",
      "token": "$gateway_token"
    },
    "tailscale": {
      "mode": "off",
      "resetOnExit": false
    },
    "nodes": {
      "denyCommands": [
        "camera.snap",
        "camera.clip",
        "screen.record",
        "calendar.add",
        "contacts.add",
        "reminders.add"
      ]
    }
  },
  "plugins": {
    "load": {
      "paths": [
        "$BCN_PLUGIN_LOAD_DIR"
      ]
    },
    "entries": {
      "openclaw-channel-bcn": {
        "enabled": true
      }
    }
  }
}
EOF
    ) || return 1
    chmod 600 "$config_file" || return 1

    # Copy provider keys if exists
    if [ -f "$HOME/.config/moltis/provider_keys.json" ]; then
        mkdir -p "$profile_dir/config"
        cp "$HOME/.config/moltis/provider_keys.json" "$profile_dir/config/" 2>/dev/null || true
    fi

    info "Profile directory setup complete: $profile ($bot_id)"
}
