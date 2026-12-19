#!/usr/bin/env bash
# CLI profile selection and confirmation helpers.
validate_hybrid_profile_options() {
    if { [ -n "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" ] && [ -z "${CLAUDE_PROFILE_DIR:-}" ]; } || \
       { [ -z "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" ] && [ -n "${CLAUDE_PROFILE_DIR:-}" ]; }; then
        log_error "--exclusive-profile-dir and --claude-profile-dir must be provided together"
        return 1
    fi
    if { [ -n "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" ] || [ -n "${CLAUDE_PROFILE_DIR:-}" ]; } && \
       [ -z "${BOTS_PROFILE_DIR:-}" ]; then
        log_error "hybrid custom Claude mode requires --profile-dir, --exclusive-profile-dir, and --claude-profile-dir together"
        return 1
    fi
    if [ -n "${CLAUDE_PROFILE_DIR:-}" ]; then
        if [ "$#" -ne 1 ] || { [ "$1" != hybrid ] && [ "$1" != merchant_hybrid ]; }; then
            log_error "--claude-profile-dir and --exclusive-profile-dir only support hybrid"
            return 1
        fi
    fi
}

hybrid_confirm_choice() {
    local configured_value="$1"
    local prompt="$2"
    local answer=""

    case "$configured_value" in
        1|true|TRUE|yes|YES|y|Y)
            return 0
            ;;
        0|false|FALSE|no|NO|n|N)
            return 1
            ;;
        '')
            ;;
        *)
            log_error "Invalid yes/no value: ${configured_value}"
            return 2
            ;;
    esac

    if [ -t 0 ] && [ -r /dev/tty ] && [ -w /dev/tty ]; then
        printf '%s [y/N]: ' "$prompt" >&2
        read -r answer </dev/tty || return 2
        case "$answer" in
            Y|y|YES|Yes|yes)
                return 0
                ;;
            *)
                return 1
                ;;
        esac
    fi

    log_error "Interactive confirmation required: ${prompt}"
    return 2
}

hybrid_enable_default_claude_profile() {
    BOTS_EXCLUDED_PROFILE_SOURCE="${MERCHANT_HYBRID_DEFAULT_EXCLUDED_PROFILE_SOURCE}"
    CLAUDE_PROFILE_DIR="${MERCHANT_HYBRID_DEFAULT_CLAUDE_PROFILE_DIR}"
}

apply_hybrid_profile_defaults() {
    local target_command="$1"
    shift

    case "$target_command" in
        setup|start|restart)
            ;;
        *)
            return 0
            ;;
    esac
    if [ "$#" -ne 1 ]; then
        return 0
    fi

    if [ "$target_command" = "restart" ] && \
       { [ "$1" = hybrid ] || [ "$1" = merchant_hybrid ]; } && \
       [ "${HYBRID_PROFILE_OPTIONS_EXPLICIT:-0}" != "1" ]; then
        if [ ! -f "$HYBRID_STATE_FILE" ]; then
            log_error "No active hybrid runtime state to restart. Run start hybrid first."
            return 1
        fi
        HYBRID_RESTART_FROM_STATE=1
        export HYBRID_RESTART_FROM_STATE
        hybrid_restore_runtime_state || return 1
        if [ -z "${SINGLEBOX_MODEL_CONFIG_MODE:-}" ]; then
            log_error "The previous hybrid runtime does not record its model configuration mode."
            log_error "Run start hybrid once to create restartable runtime state."
            return 1
        fi
        if [ "$SINGLEBOX_MODEL_CONFIG_MODE" = "home" ]; then
            SINGLEBOX_MODEL_CONFIG_HOME_CONFIRMED=1
            export SINGLEBOX_MODEL_CONFIG_HOME_CONFIRMED
        fi
        log_info "hybrid restart restored the previous runtime selection without prompting"
        return 0
    fi

    case "$1" in
        hybrid|merchant_hybrid)
            if [ -z "${BOTS_PROFILE_DIR:-}" ] && \
               [ -z "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" ] && \
               [ -z "${CLAUDE_PROFILE_DIR:-}" ]; then
                BOTS_PROFILE_DIR="${HYBRID_DEFAULT_PROFILE_DIR}"
                local choice_rc=0
                hybrid_confirm_choice "${HYBRID_USE_CLAUDE_CODE:-}" "Use Claude Code for the platform-data bot?" || choice_rc=$?
                case "$choice_rc" in
                    0)
                        HYBRID_USE_CLAUDE_CODE=1
                        hybrid_enable_default_claude_profile
                        log_info "hybrid profile configuration resolved mode=default-mixed excluded_source=${BOTS_EXCLUDED_PROFILE_SOURCE}"
                        ;;
                    1)
                        HYBRID_USE_CLAUDE_CODE=0
                        log_info "hybrid profile configuration resolved mode=default-openclaw-only"
                        ;;
                    *)
                        log_error "Set HYBRID_USE_CLAUDE_CODE=yes or no for non-interactive startup."
                        return 1
                        ;;
                esac
                HYBRID_RUNTIME_SELECTION_EXPLICIT=1
                export HYBRID_USE_CLAUDE_CODE HYBRID_RUNTIME_SELECTION_EXPLICIT
            elif [ -n "${BOTS_PROFILE_DIR:-}" ] && \
                 [ -z "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" ] && \
                 [ -z "${CLAUDE_PROFILE_DIR:-}" ]; then
                HYBRID_RUNTIME_SELECTION_EXPLICIT=1
                export HYBRID_RUNTIME_SELECTION_EXPLICIT
                log_info "hybrid profile configuration resolved mode=openclaw-only"
            elif [ -n "${BOTS_PROFILE_DIR:-}" ] && \
                 [ -n "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" ] && \
                 [ -n "${CLAUDE_PROFILE_DIR:-}" ]; then
                HYBRID_RUNTIME_SELECTION_EXPLICIT=1
                export HYBRID_RUNTIME_SELECTION_EXPLICIT
                log_info "hybrid profile configuration resolved mode=custom-mixed excluded_source=${BOTS_EXCLUDED_PROFILE_SOURCE}"
            fi
            ;;
    esac
}

prepare_hybrid_claude_runtime_choice() {
    local target_command="$1"
    shift

    case "$target_command" in
        setup|start|restart)
            ;;
        *)
            return 0
            ;;
    esac
    if [ "$#" -ne 1 ] || { [ "$1" != hybrid ] && [ "$1" != merchant_hybrid ]; }; then
        return 0
    fi
    [ -n "${CLAUDE_PROFILE_DIR:-}" ] || return 0

    local claude_cli=""
    claude_cli="$(claude_relay_find_cli 2>/dev/null || true)"
    if [ -z "$claude_cli" ]; then
        if [ "${HYBRID_RESTART_FROM_STATE:-0}" = "1" ]; then
            log_error "Claude Code from the previous hybrid runtime is no longer available; restart will not install it interactively."
            log_error "Run start hybrid to repair or change the runtime selection."
            return 1
        fi
        local install_rc=0
        hybrid_confirm_choice "${HYBRID_INSTALL_CLAUDE_CODE:-}" "Claude Code was not found. Install it now?" || install_rc=$?
        case "$install_rc" in
            0)
                claude_relay_install_cli || return 1
                claude_cli="$(claude_relay_find_cli 2>/dev/null || true)"
                ;;
            1)
                log_error "Claude Code is required for this hybrid configuration; startup cancelled."
                return 1
                ;;
            *)
                log_error "Set HYBRID_INSTALL_CLAUDE_CODE=yes or no for non-interactive startup."
                return 1
                ;;
        esac
    fi
    [ -n "$claude_cli" ] || {
        log_error "Claude Code installation completed but the claude executable is still unavailable."
        return 1
    }
    log_info "Claude Code found: ${claude_cli}"

    case "${HYBRID_CLAUDE_CONFIG_MODE:-}" in
        env|env-local|manual)
            HYBRID_CLAUDE_CONFIG_MODE="env-local"
            ;;
        user)
            ;;
        '')
            HYBRID_CLAUDE_CONFIG_MODE="env-local"
            ;;
        *)
            log_error "Invalid HYBRID_CLAUDE_CONFIG_MODE: ${HYBRID_CLAUDE_CONFIG_MODE}"
            log_error "Valid values: env-local, user"
            return 1
            ;;
    esac

    if [ "$HYBRID_CLAUDE_CONFIG_MODE" = "env-local" ]; then
        SINGLEBOX_MODEL_CONFIG_MODE="manual"
        export SINGLEBOX_MODEL_CONFIG_MODE
        claude_relay_prepare_env_local_model || return 1
        log_info "Claude Code model configuration uses .env.local by default."
    else
        log_info "Claude Code will keep the user's model configuration."
    fi
    export HYBRID_CLAUDE_CONFIG_MODE
}

