# shellcheck shell=bash
# Sourced by ../start_bcs_bots.sh: OpenClaw model config reuse and JSON generation.

build_env_openclaw_models_json() {
    local provider_id="${OPENCLAW_OPENAI_PROVIDER_ID:-openai-compatible}"
    local model_name="${OPENCLAW_OPENAI_MODEL_NAME:-$OPENCLAW_OPENAI_MODEL_ID}"
    local model_api="${OPENCLAW_OPENAI_MODEL_API:-openai-completions}"

    jq -cn \
        --arg provider_id "$provider_id" \
        --arg base_url "$OPENCLAW_OPENAI_BASE_URL" \
        --arg api_key "$OPENCLAW_OPENAI_API_KEY" \
        --arg model_id "$OPENCLAW_OPENAI_MODEL_ID" \
        --arg model_name "$model_name" \
        --arg model_api "$model_api" \
        '{
          mode: "merge",
          providers: {
            ($provider_id): {
              baseUrl: $base_url,
              apiKey: $api_key,
              auth: "api-key",
              api: $model_api,
              models: [
                {
                  id: $model_id,
                  name: $model_name,
                  api: $model_api,
                  input: ["text"]
                }
              ]
            }
          }
        }'
}

build_env_openclaw_agent_model_fields_json() {
    local provider_id="${OPENCLAW_OPENAI_PROVIDER_ID:-openai-compatible}"
    local model_name="${OPENCLAW_OPENAI_MODEL_NAME:-$OPENCLAW_OPENAI_MODEL_ID}"

    jq -cn \
        --arg provider_id "$provider_id" \
        --arg model_id "$OPENCLAW_OPENAI_MODEL_ID" \
        --arg model_name "$model_name" \
        '{
      model: {
        primary: ($provider_id + "/" + $model_id)
      },
      models: {
        ($provider_id + "/" + $model_id): {
          alias: $model_name
        }
      }
    }'
}

load_openclaw_model_config_source() {
    local source="$1"

    if ! jq -e . "$source" >/dev/null 2>&1; then
        warn "OpenClaw model config source is not valid JSON, ignoring: $source"
        return 1
    fi

    if ! jq -e '(.models? != null) or (.agents.defaults.model? != null) or (.agents.defaults.models? != null) or (.agents.defaults.imageModel? != null)' "$source" >/dev/null; then
        warn "OpenClaw config source has no model fields, ignoring: $source"
        return 1
    fi

    OPENCLAW_MODELS_JSON="$(jq -c '.models // empty' "$source")"
    OPENCLAW_AGENT_MODEL_FIELDS_JSON="$(
        jq -c '
          {}
          + (if .agents.defaults.model? != null then {model: .agents.defaults.model} else {} end)
          + (if .agents.defaults.models? != null then {models: .agents.defaults.models} else {} end)
          + (if .agents.defaults.imageModel? != null then {imageModel: .agents.defaults.imageModel} else {} end)
        ' "$source"
    )"
    return 0
}

confirm_openclaw_model_config_reuse() {
    local source="$1"
    local answer

    if [ -t 0 ] && [ -t 1 ]; then
        printf "Reuse OpenClaw model config from %s for 5bot profiles? [Y/n] " "$source" >/dev/tty
        read -r answer </dev/tty || answer=""
        case "$answer" in
            n|N|no|No|NO)
                warn "Skipped OpenClaw model config source: $source"
                return 1
                ;;
        esac
        info "Reusing OpenClaw model config after user confirmation: $source"
        return 0
    fi

    info "Non-interactive mode; reusing OpenClaw model config by default: $source"
    return 0
}

prepare_openclaw_model_config() {
    local source="${OPENCLAW_MODEL_CONFIG_SOURCE}"

    if [ -n "${OPENCLAW_OPENAI_BASE_URL:-}" ] || [ -n "${OPENCLAW_OPENAI_API_KEY:-}" ] || [ -n "${OPENCLAW_OPENAI_MODEL_ID:-}" ]; then
        if [ -z "${OPENCLAW_OPENAI_BASE_URL:-}" ] || [ -z "${OPENCLAW_OPENAI_API_KEY:-}" ] || [ -z "${OPENCLAW_OPENAI_MODEL_ID:-}" ]; then
            warn "Incomplete OpenAI-compatible model env config; ignoring OPENCLAW_OPENAI_*."
            warn "Set OPENCLAW_OPENAI_BASE_URL, OPENCLAW_OPENAI_API_KEY, and OPENCLAW_OPENAI_MODEL_ID together."
        else
            OPENCLAW_MODELS_JSON="$(build_env_openclaw_models_json)"
            OPENCLAW_AGENT_MODEL_FIELDS_JSON="$(build_env_openclaw_agent_model_fields_json)"
            info "Using OPENCLAW_OPENAI_BASE_URL / OPENCLAW_OPENAI_API_KEY / OPENCLAW_OPENAI_MODEL_ID for 5bot model config."
            return 0
        fi
    fi

    if [ -f "$source" ] && load_openclaw_model_config_source "$source"; then
        if confirm_openclaw_model_config_reuse "$source"; then
            info "Only model-related fields are copied into isolated 5bot profiles; the source config is unchanged."
            return 0
        fi
    fi

    OPENCLAW_MODELS_JSON=""
    OPENCLAW_AGENT_MODEL_FIELDS_JSON="{}"
    warn "No OpenClaw model config found for 5bot profiles."
    warn "Set OPENCLAW_MODEL_CONFIG_SOURCE=$HOME/.openclaw/openclaw.json or OPENCLAW_OPENAI_BASE_URL / OPENCLAW_OPENAI_API_KEY / OPENCLAW_OPENAI_MODEL_ID to enable real model replies."
    warn "BCS, plugin connection, session creation, and onboard can still be verified without model credentials."
}

build_agent_defaults_json() {
    local workspace_dir="$1"

    jq -cn \
        --arg workspace "$workspace_dir" \
        --argjson model_fields "$OPENCLAW_AGENT_MODEL_FIELDS_JSON" \
        '$model_fields + {
          workspace: $workspace,
          compaction: {
            mode: "safeguard"
          },
          maxConcurrent: 4,
          subagents: {
            maxConcurrent: 8
          }
        }'
}
