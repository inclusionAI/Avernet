#!/usr/bin/env bash
# singlebox/modules/bcs_frontend.sh — Composite module: BCS + frontend with LOCAL_MODE handling
[[ -n "${_BCS_FRONTEND_SH_LOADED:-}" ]] && return 0
_BCS_FRONTEND_SH_LOADED=1

# The composite forces the LEGACY panel scripts (devs:local:oss / devs:dev,
# neither of which exists in apps/frontend-nextgen or the internal teamclaw
# checkout) and its 'bcs frontend' expansion never starts the Gateway the
# non-legacy UIs' OpenAPI/auth routes target. Refuse loudly up front instead
# of leaving a half-started stack: BCS up, frontend dead on "Missing script"
# or a UI whose every proxied call 5xxs.
bcs_frontend_guard_variant() {
    if [ "${FRONTEND_VARIANT:-legacy}" != legacy ]; then
        log_error "The bcs_frontend composite serves the legacy BCS panel: its frontend scripts (devs:local:oss / devs:dev) do not exist in the ${FRONTEND_VARIANT} frontend, and the group does not compose the Gateway that a ${FRONTEND_VARIANT} workbench needs."
        log_error "For the ${FRONTEND_VARIANT} workbench use: ./singlebox/singlebox.sh $(singlebox_mode_option) start all"
        return 1
    fi
}

bcs_frontend_setup() {
    bcs_frontend_guard_variant || return 1
    bcs_setup || return 1
    frontend_setup || return 1
}

bcs_frontend_start() {
    bcs_frontend_guard_variant || return 1
    if [ "$LOCAL_MODE" != true ]; then
        log_info "Non-local BCS mode expects required external proxies to be started by the caller"
    else
        log_info "Using local BCS mode; no external proxy bootstrap required"
    fi
    mkdir -p "${LOG_DIR}"
    resolve_bcs_server_env

    bcs_start || return 1

    # Set frontend dev script based on LOCAL_MODE
    local old_frontend_script="${FRONTEND_DEV_SCRIPT:-}"
    if [ "$LOCAL_MODE" = true ]; then
        export FRONTEND_DEV_SCRIPT=devs:local:oss
    else
        export FRONTEND_DEV_SCRIPT=devs:dev
    fi

    export SINGLEBOX_DEFER_FRONTEND_READY_HINT=1
    local frontend_start_rc=0
    frontend_start || frontend_start_rc=$?
    unset SINGLEBOX_DEFER_FRONTEND_READY_HINT

    # Restore original FRONTEND_DEV_SCRIPT
    if [ -n "$old_frontend_script" ]; then
        export FRONTEND_DEV_SCRIPT="$old_frontend_script"
    else
        unset FRONTEND_DEV_SCRIPT
    fi
    if [ "$frontend_start_rc" -ne 0 ]; then
        return "$frontend_start_rc"
    fi

    bcs_ready || {
        log_error "BCS is not ready after startup"
        return 1
    }
    frontend_ready || {
        log_error "frontend is not ready after startup"
        return 1
    }
    if [ "$LOCAL_MODE" = true ]; then
        print_local_stack_ready_banner
    else
        print_local_stack_ready_banner "BCS + frontend startup checks passed"
    fi
}

bcs_frontend_stop() {
    frontend_stop
    bcs_stop
}

bcs_frontend_restart() {
    bcs_frontend_stop
    sleep 2
    bcs_frontend_start
}

bcs_frontend_clean() {
    bcs_clean_config
}

bcs_frontend_status() {
    bcs_status
    frontend_status
}

bcs_frontend_help() {
    echo "bcs_frontend - BCS + BCN frontend E2E shortcut (ports ${BCS_PORT}, ${FRONTEND_PORT:-8000})"
    if [ "$LOCAL_MODE" = true ]; then
        echo "  local: BCS + frontend devs:local:oss"
    else
        echo "  dev:   BCS dev env + skip default onboard + frontend devs:dev"
    fi
}
