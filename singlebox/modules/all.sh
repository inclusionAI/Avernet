#!/usr/bin/env bash
# singlebox/modules/all.sh — Group module: current all group
[[ -n "${_ALL_SH_LOADED:-}" ]] && return 0
_ALL_SH_LOADED=1

# Canonical service orders — single source of truth for the "all" group.
# toolchain is NOT included here — use `install-tools` command separately.
#
# Full singlebox stack: BAAS/backend create the developer runtime, BCS runs
# collaboration, bots starts the 5 local profiles, gateway publishes the local
# OpenAPI/auth routes, demo_bot installs its skills through that gateway, and
# then frontend exposes the workbench. BCN onboarding remains an explicit
# product action.
#
# Gateway is independent of FRONTEND_VARIANT: nextgen/teamclaw consume it as a
# frontend upstream, while legacy's demo_bot still needs it for local Skill
# upload. It therefore belongs to the canonical start order for every variant.
SETUP_ORDER=(baas backend bcs bcsfuse bots gateway frontend)
START_ORDER=(baas backend bcsfuse bcs bots gateway demo_bot frontend)
# STOP (and clean) reverse the canonical start order. gateway_stop is a no-op
# when the gateway is not running, so stopping a partial stack stays safe.
STOP_ORDER=(frontend gateway demo_bot bots bcsfuse bcs backend baas)

all_setup() {
    for svc in "${SETUP_ORDER[@]}"; do
        if type -t "${svc}_setup" &>/dev/null; then
            log_info ">>> Setting up ${svc}..."
            "${svc}_setup" || {
                log_error "${svc} setup failed"
                return 1
            }
        else
            log_warn "No setup function for ${svc} — skipping"
        fi
    done
}

all_start() {
    SINGLEBOX_COMMAND=start check_prereqs_for_services ${START_ORDER[*]} || return 1
    mkdir -p "${LOG_DIR}"
    local started_services=()
    local svc

    for svc in "${START_ORDER[@]}"; do
        # These branches only share already-ready Backend/BCS/Gateway services.
        # Start them together when reaching the canonical tail of the order.
        if [ "$svc" = "frontend" ]; then
            continue
        fi
        if [ "$svc" = "demo_bot" ]; then
            local parallel_rc=0
            all_start_demo_and_frontend || parallel_rc=$?
            # Include both attempts: a failed start may have partial resources.
            started_services+=(demo_bot frontend)
            if [ "$parallel_rc" -ne 0 ]; then
                all_rollback_started_services "${started_services[@]}"
                return "$parallel_rc"
            fi
            continue
        fi
        if type -t "${svc}_start" &>/dev/null; then
            log_info ">>> Starting ${svc}..."
            local start_rc=0
            "${svc}_start" || start_rc=$?
            if [ "$start_rc" -ne 0 ]; then
                log_error "${svc} start failed"
                all_rollback_started_services "${started_services[@]}"
                return "$start_rc"
            fi
            started_services+=("$svc")
        else
            log_warn "No start function for ${svc} — skipping"
        fi
    done

    for svc in "${START_ORDER[@]}"; do
        if type -t "${svc}_ready" &>/dev/null; then
            "${svc}_ready" || {
                log_error "${svc} is not ready after startup"
                all_rollback_started_services "${started_services[@]}"
                return 1
            }
        fi
    done

    print_local_stack_ready_banner
}

all_cancel_demo_and_frontend() {
    local exit_code="${1:-143}"
    local pid attempt alive
    trap - INT TERM
    for pid in "${_all_parallel_workers[@]}"; do
        kill -TERM -- "-$pid" 2>/dev/null || true
        kill -TERM "$pid" 2>/dev/null || true
    done
    for attempt in 1 2 3 4 5 6 7 8 9 10; do
        alive=0
        for pid in "${_all_parallel_workers[@]}"; do
            if kill -0 "$pid" 2>/dev/null || kill -0 -- "-$pid" 2>/dev/null; then
                alive=1
                break
            fi
        done
        [ "$alive" -eq 0 ] && break
        sleep 0.05
    done
    for pid in "${_all_parallel_workers[@]}"; do
        kill -KILL -- "-$pid" 2>/dev/null || true
        kill -KILL "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    done
    if [ -n "${_all_parallel_temp_dir:-}" ]; then
        rm -rf "$_all_parallel_temp_dir"
        _all_parallel_temp_dir=""
    fi
    all_rollback_started_services "${_all_parallel_rollback_services[@]}"
    exit "$exit_code"
}

all_start_demo_and_frontend() {
    local temp_dir svc i status rc=0 prev_term_trap prev_int_trap
    local branches=(demo_bot frontend)
    temp_dir="$(mktemp -d)" || return 1
    _all_parallel_temp_dir="$temp_dir"
    _all_parallel_workers=()
    _all_parallel_rollback_services=("${started_services[@]}" demo_bot frontend)
    prev_term_trap="$(trap -p TERM || true)"
    prev_int_trap="$(trap -p INT || true)"
    trap 'all_cancel_demo_and_frontend 143' TERM
    trap 'all_cancel_demo_and_frontend 130' INT
    set -m
    for svc in "${branches[@]}"; do
        (
            export SINGLEBOX_DEFER_FRONTEND_READY_HINT=1
            if type -t "${svc}_start" &>/dev/null; then
                "${svc}_start"
            else
                log_warn "No start function for ${svc} — skipping"
            fi
        ) > "$temp_dir/$svc.log" 2>&1 &
        _all_parallel_workers+=("$!")
    done
    set +m
    for i in "${!_all_parallel_workers[@]}"; do
        svc="${branches[$i]}"
        status=0
        wait "${_all_parallel_workers[$i]}" || status=$?
        cat "$temp_dir/$svc.log"
        if [ "$status" -ne 0 ]; then
            log_error "${svc} start failed (exit=$status)"
            [ "$rc" -ne 0 ] || rc="$status"
        fi
    done
    rm -rf "$temp_dir"
    _all_parallel_temp_dir=""
    _all_parallel_workers=()
    _all_parallel_rollback_services=()
    if [ -n "$prev_term_trap" ]; then
        eval "$prev_term_trap"
    else
        trap - TERM
    fi
    if [ -n "$prev_int_trap" ]; then
        eval "$prev_int_trap"
    else
        trap - INT
    fi
    return "$rc"
}

all_rollback_started_services() {
    local started=("$@")
    local idx svc
    if [ "${#started[@]}" -eq 0 ]; then
        return 0
    fi

    log_warn "Rolling back started services after startup failure..."
    for ((idx=${#started[@]}-1; idx>=0; idx--)); do
        svc="${started[$idx]}"
        if type -t "${svc}_stop" &>/dev/null; then
            "${svc}_stop" || log_warn "${svc} rollback stop failed, continuing..."
        fi
    done
}

all_stop() {
    # Stop services in reverse start order
    for svc in "${STOP_ORDER[@]}"; do
        if type -t "${svc}_stop" &>/dev/null; then
            "${svc}_stop" || log_warn "${svc} stop failed, continuing..."
        fi
    done
}

all_restart() {
    all_stop
    sleep 2
    all_start
}

all_clean() {
    local svc rc=0 svc_rc=0 bots_clean_failed=false bcs_preflight_failed=false bcs_preflight_done=false
    for svc in "${STOP_ORDER[@]}"; do
        if [ "$svc" = bots ] && type -t bcs_clean_preflight &>/dev/null; then
            log_info ">>> Verifying and stopping bcs before resetting bots..."
            svc_rc=0
            bcs_clean_preflight || svc_rc=$?
            if [ "$svc_rc" -ne 0 ]; then
                rc=$svc_rc
                bcs_preflight_failed=true
                log_error "Skipping bots reset because bcs preflight failed; preserving local bot sessions and BCS database"
                continue
            fi
            bcs_preflight_done=true
        fi
        if [ "$svc" = bcs ]; then
            if [ "$bcs_preflight_failed" = true ]; then
                continue
            fi
            if [ "$bots_clean_failed" = true ]; then
                log_error "Skipping bcs clean because bots reset failed; preserving local BCS database"
                continue
            fi
            if [ "$bcs_preflight_done" = true ] && type -t bcs_clean_delete_files &>/dev/null; then
                log_info ">>> Cleaning bcs..."
                svc_rc=0
                bcs_clean_delete_files || svc_rc=$?
                [ "$svc_rc" -ne 0 ] && rc=$svc_rc
                continue
            fi
        fi
        if [ "$svc" = bots ] && type -t bots_reset_local_state &>/dev/null; then
            log_info ">>> Resetting ${svc} local state..."
            svc_rc=0
            BCS_BAAS_PROVIDER_LOCAL_ONLY=1 bots_reset_local_state || svc_rc=$?
            if [ "$svc_rc" -ne 0 ]; then
                rc=$svc_rc
                bots_clean_failed=true
            fi
        elif type -t "${svc}_clean" &>/dev/null; then
            log_info ">>> Cleaning ${svc}..."
            svc_rc=0
            "${svc}_clean" || svc_rc=$?
            if [ "$svc_rc" -ne 0 ]; then
                rc=$svc_rc
                if [ "$svc" = bots ]; then
                    bots_clean_failed=true
                fi
            fi
        else
            log_warn "No clean function for ${svc} — skipping"
        fi
    done
    return "$rc"
}

all_status() {
    echo ""
    echo "Service Status:"
    echo "==============="
    echo ""

    for svc in "${START_ORDER[@]}"; do
        if type -t "${svc}_status" &>/dev/null; then
            "${svc}_status"
        fi
    done

    echo ""
    if [ "${SINGLEBOX_MODE:-standalone}" = "standalone" ]; then
        echo "Mode: STANDALONE (isolated BCS runtime + OpenClaw root)"
        echo "Logs: ${LOG_DIR}"
        echo "BCS runtime: ${STANDALONE_RUNTIME_DIR}"
        echo "BCSFuse runtime: ${BCSFUSE_RUNTIME_DIR}"
        echo "OpenClaw root: ${STANDALONE_OPENCLAW_ROOT}"
        echo "Bot profiles: ${OPENCLAW_PROFILE_ROOT}"
        echo "Bot workspaces: ${OPENCLAW_WORKSPACE_ROOT}"
        echo "Plugin links: ${OPENCLAW_EXTENSIONS_ROOT}"
    else
        echo "Mode: $([ "$LOCAL_MODE" = true ] && echo "LOCAL (BCS SQLite)" || echo "DEV (external MySQL-compatible proxy)")"
        echo "Logs: ${LOG_DIR}"
        echo "Runtime data: ${RUNTIME_DATA_DIR}"
        if [ "$LOCAL_MODE" = true ]; then
            echo "BCS SQLite DB: ${DEP_DIR}/bcs_data/bcs.db"
        fi
        echo "Bot data: ${LOCAL_BOTS_DIR}"
    fi
    echo ""
}

all_help() {
    echo "all - BAAS + Backend + BCS + BCSFuse + 5 local bots + demo bot + frontend stack"
}
