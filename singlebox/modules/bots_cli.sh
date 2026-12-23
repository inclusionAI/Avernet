#!/usr/bin/env bash
# Destructive commands must not inherit an implicit target or confirmation.
bots_purge_cli() {
    local profile='' allow_resident=false dir='' port='' target=false standalone=false
    local BOTS_PROFILE_DIR="${BOTS_PROFILE_DIR:-}" BCS_PORT="${BCS_PORT:-$DEFAULT_BCS_PORT}"

    while [ "$#" -gt 0 ]; do
        case "$1" in
            --standalone|-s|standalone)
                [ "$standalone" = false ] && [ "$target" = false ] || {
                    log_error "Use --standalone only once, before purge bots"
                    return 1
                }
                standalone=true
                shift
                ;;
            --bcs-port|-bp)
                if [ -n "$port" ] || [ -z "${2:-}" ]; then
                    log_error "Specify --bcs-port PORT only once"
                    return 1
                fi
                port="$2"
                BCS_PORT="$port"
                shift 2
                ;;
            purge)
                if [ "$target" = true ] || [ "${2:-}" != bots ]; then
                    log_error "purge requires exactly one explicit target: bots"
                    return 1
                fi
                target=true
                shift 2
                ;;
            --profile-dir)
                if [ "$target" != true ] || [ -n "$dir" ] || [[ ! ${2:-} =~ [^[:space:]] || $2 == -* || $2 == *[[:cntrl:]]* ]]; then
                    log_error "Specify --profile-dir DIR only once after purge bots"
                    return 1
                fi
                dir="$2"
                BOTS_PROFILE_DIR="$dir"
                shift 2
                ;;
            --bot-profile=*)
                if [ "$target" != true ] || [ -n "$profile" ] || [[ ! ${1#*=} =~ ^[A-Za-z0-9_-]+$ ]]; then
                    log_error "Specify --bot-profile=NAME only once after purge bots"
                    return 1
                fi
                profile="${1#*=}"
                shift
                ;;
            --bot-profile)
                if [ "$target" != true ] || [ -n "$profile" ] || [[ ! ${2:-} =~ ^[A-Za-z0-9_][A-Za-z0-9_-]*$ ]]; then
                    log_error "Specify --bot-profile NAME only once after purge bots"
                    return 1
                fi
                profile="$2"
                shift 2
                ;;
            --allow-resident)
                if [ -z "$profile" ] || [ "$allow_resident" = true ]; then
                    log_error "--allow-resident requires purge bots --bot-profile NAME and cannot be repeated"
                    return 1
                fi
                allow_resident=true
                shift
                ;;
            *)
                log_error "Expected: purge bots [--profile-dir DIR] [--bot-profile NAME [--allow-resident]]"
                return 1
                ;;
        esac
    done

    if [ "$target" != true ] || [[ ! $BCS_PORT =~ ^[1-9][0-9]{0,4}$ ]] || [ "$BCS_PORT" -gt 65535 ]; then
        log_error "Expected purge bots with a valid BCS port"
        return 1
    fi
    validate_hybrid_profile_options bots || return $?
    apply_singlebox_mode_defaults || return $?
    resolve_bcs_server_env || return $?
    export LOCAL_DEV_MODE=true SINGLEBOX_MODE=standalone SINGLEBOX_COMMAND=purge
    bots_purge "$profile" "$allow_resident"
}
