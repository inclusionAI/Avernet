#!/usr/bin/env bash
# singlebox/modules/bcs.sh — BCS (Bot Coordination Service) module
[[ -n "${_BCS_SH_LOADED:-}" ]] && return 0
_BCS_SH_LOADED=1

source "$(dirname "${BASH_SOURCE[0]}")/principal_env.sh" || return $?

# Service-specific constants
DEFAULT_BCS_PORT="21000"
BCS_PORT="${BCS_PORT:-${DEFAULT_BCS_PORT}}"
BCS_LOG="${LOG_DIR}/bcs.log"
BCS_BOTS_STACK_LOG="${LOG_DIR}/bcs_bots_stack.log"
BCS_BOTS_STACK_PID_FILE="${DEP_DIR}/bcs_bots_stack.pid"
BCS_RUNTIME_CONFIG_DIR="${DEP_DIR}/bcs-config"
BCS_PANEL_ASSET_DIR="${BCS_DIR}/assets/panel"
BCS_BOT_PORTS_FILE="${BCS_BOT_PORTS_FILE:-${DEP_DIR}/bcs_bot_ports.env}"
BCS_BOT_PORT_AUTO="${BCS_BOT_PORT_AUTO:-0}"
BOT1_PORT="${BOT1_PORT:-30001}"
BOT2_PORT="${BOT2_PORT:-30011}"
BOT3_PORT="${BOT3_PORT:-30021}"
BOT4_PORT="${BOT4_PORT:-30031}"
BOT5_PORT="${BOT5_PORT:-30041}"

bcs_bot_profile_dir() {
    local profile="$1"
    local root="${OPENCLAW_PROFILE_ROOT:-$HOME}"
    local prefix="${OPENCLAW_PROFILE_PREFIX-.openclaw-}"
    printf '%s/%s%s\n' "$root" "$prefix" "$profile"
}

bcs_port_has_healthy_server() {
    local payload
    payload="$(curl --noproxy '*' --connect-timeout 1 --max-time 2 -s "http://127.0.0.1:${BCS_PORT}/health" 2>/dev/null || true)"
    printf '%s\n' "$payload" | grep -Eq '"service"[[:space:]]*:[[:space:]]*"bcs"'
}

source "$(dirname "${BASH_SOURCE[0]}")/bcs_runtime_config.sh"

# Build BCS, bcs-cli, and bcs-admin.
build_bcs() {
    log_info "Building BCS, bcs-cli, and bcs-admin..."

    # Check Rust is installed
    if ! check_rust_installed; then
        log_error "Rust/Cargo not found. Run: $0 setup"
        return 1
    fi

    # Check protobuf is installed
    if ! check_protobuf_installed; then
        log_error "protobuf not found. Run: $0 setup"
        return 1
    fi

    # Check directory exists
    if ! check_directory_exists "${BCS_DIR}" "bcs"; then
        return 1
    fi

    cd "${BCS_DIR}"

    # Build the binaries required by both the BCS server and the 5-bot local stack.
    if ! cargo build --package bcs --package bcs-cli --package bcs-admin; then
        log_error "Failed to build BCS, bcs-cli, and bcs-admin"
        return 1
    fi

    log_info "BCS, bcs-cli, and bcs-admin built successfully"
}

install_bcs_panel_asset_deps() {
    if [ ! -f "${BCS_PANEL_ASSET_DIR}/package.json" ]; then
        log_info "BCS panel asset package not found, skipping dependency install"
        return 0
    fi

    if ! check_node_available; then
        log_error "Node.js v${REQUIRED_NODE_MAJOR}+ not found. Run: $0 install-tools"
        return 1
    fi
    if ! check_command npm; then
        log_error "npm not found. Install Node.js ${REQUIRED_NODE_MAJOR}+ with npm first."
        return 1
    fi

    if ! bcs_panel_asset_deps_stale; then
        log_info "BCS panel asset dependencies are up to date, skipping npm install"
        return 0
    fi

    log_info "Installing BCS panel asset dependencies..."
    cd "${BCS_PANEL_ASSET_DIR}"

    # --no-audit/--no-fund: npm's legacy audit endpoint is being retired
    # ("This endpoint is being retired. Use the bulk advisory endpoint
    # instead"), and the call now stalls for ~7m before npm gives up and
    # prints neither "audited N packages" nor a vulnerability count. The
    # stall is a fixed cost per invocation, not proportional to the tree:
    # these 33 packages took 421s with audit on and 3s with it off, for an
    # identical node_modules. Auditing here was never a gate either — it
    # printed advisories into a CI log nobody reads. Same flags as the
    # claude_relays.sh gateway build.
    if [ -f package-lock.json ]; then
        if ! HUSKY=0 npm ci --registry="${NPM_REGISTRY_URL}" --no-audit --no-fund; then
            log_error "Failed to install BCS panel asset dependencies"
            return 1
        fi
    elif ! HUSKY=0 npm install --registry="${NPM_REGISTRY_URL}" --no-audit --no-fund; then
        log_error "Failed to install BCS panel asset dependencies"
        return 1
    fi

    log_info "BCS panel asset dependencies installed successfully"
}

bcs_panel_asset_deps_stale() {
    local marker="${BCS_PANEL_ASSET_DIR}/node_modules/.package-lock.json"

    if [ ! -d "${BCS_PANEL_ASSET_DIR}/node_modules" ]; then
        return 0
    fi
    if [ ! -f "$marker" ]; then
        return 0
    fi
    if [ "${BCS_PANEL_ASSET_DIR}/package.json" -nt "$marker" ]; then
        return 0
    fi
    if [ -f "${BCS_PANEL_ASSET_DIR}/package-lock.json" ] && [ "${BCS_PANEL_ASSET_DIR}/package-lock.json" -nt "$marker" ]; then
        return 0
    fi

    return 1
}

bcs_panel_asset_stale() {
    local output="${BCS_PANEL_ASSET_DIR}/dist/index.umd.js"
    local input

    if [ ! -f "$output" ]; then
        return 0
    fi
    while IFS= read -r input; do
        if [ "$input" -nt "$output" ]; then
            return 0
        fi
    done < <(
        find "${BCS_PANEL_ASSET_DIR}" \
            -path "${BCS_PANEL_ASSET_DIR}/node_modules" -prune -o \
            -path "${BCS_PANEL_ASSET_DIR}/dist" -prune -o \
            -type f -print
    )
    return 1
}

build_bcs_panel_asset() {
    if [ ! -f "${BCS_PANEL_ASSET_DIR}/package.json" ]; then
        log_info "BCS panel asset package not found, skipping build"
        return 0
    fi

    if ! check_node_available; then
        log_error "Node.js v${REQUIRED_NODE_MAJOR}+ not found. Run: $0 install-tools"
        return 1
    fi
    if ! check_command npm; then
        log_error "npm not found. Install Node.js ${REQUIRED_NODE_MAJOR}+ with npm first."
        return 1
    fi

    if bcs_panel_asset_deps_stale; then
        install_bcs_panel_asset_deps || return 1
    fi

    if ! bcs_panel_asset_stale; then
        log_info "BCS panel asset is up to date, skipping npm build"
        return 0
    fi

    log_info "Building BCS panel asset..."
    cd "${BCS_PANEL_ASSET_DIR}"
    if ! npm run build; then
        log_error "Failed to build BCS panel asset"
        return 1
    fi
    if [[ ! -f "${BCS_PANEL_ASSET_DIR}/dist/index.umd.js" ]]; then
        log_error "BCS panel asset resolution failed: missing dist/index.umd.js"
        return 1
    fi
    log_info "BCS panel asset built successfully"
}

bcs_binaries_stale() {
    BCS_BUILD_REASON=""

    local bin
    for bin in \
        "${BCS_DIR}/target/debug/bcs" \
        "${BCS_DIR}/target/debug/bcs-cli" \
        "${BCS_DIR}/target/debug/bcs-admin"; do
        if [ ! -x "$bin" ]; then
            BCS_BUILD_REASON="missing binary: ${bin#${BCS_DIR}/}"
            return 0
        fi
    done

    local source
    while IFS= read -r source; do
        [ -f "$source" ] || continue
        for bin in \
            "${BCS_DIR}/target/debug/bcs" \
            "${BCS_DIR}/target/debug/bcs-cli" \
            "${BCS_DIR}/target/debug/bcs-admin"; do
            if [ "$source" -nt "$bin" ]; then
                BCS_BUILD_REASON="source newer than binary: ${source#${BCS_DIR}/}"
                return 0
            fi
        done
    done < <(
        printf '%s\n' "${BCS_DIR}/Cargo.toml" "${BCS_DIR}/Cargo.lock"
        find "${BCS_DIR}/crates" -type f \( -name '*.rs' -o -name 'Cargo.toml' -o -name 'build.rs' \)
    )

    return 1
}

bcs_port_is_occupied() {
    local rc=0
    port_is_listening "$1" || rc=$?
    return "$rc"
}

bcs_port_already_assigned() {
    case " ${_BCS_ASSIGNED_BOT_PORTS:-} " in
        *" $1 "*) return 0 ;;
        *) return 1 ;;
    esac
}

bcs_load_bot_ports() {
    [ -f "${BCS_BOT_PORTS_FILE}" ] || return 0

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
    done < "${BCS_BOT_PORTS_FILE}"
}

bcs_save_bot_ports() {
    mkdir -p "$(dirname "${BCS_BOT_PORTS_FILE}")"
    {
        echo "BOT1_PORT=${BOT1_PORT}"
        echo "BOT2_PORT=${BOT2_PORT}"
        echo "BOT3_PORT=${BOT3_PORT}"
        echo "BOT4_PORT=${BOT4_PORT}"
        echo "BOT5_PORT=${BOT5_PORT}"
    } > "${BCS_BOT_PORTS_FILE}"
}

bcs_assign_bot_ports() {
    [ "${BCS_BOT_PORT_AUTO}" = "1" ] || return 0
    if ! check_command lsof; then
        log_error "lsof is required for BCS_BOT_PORT_AUTO=1 port assignment"
        return 1
    fi

    _BCS_ASSIGNED_BOT_PORTS=""
    local spec var label preferred port probe_rc
    for spec in \
        "BOT1_PORT:CEO" \
        "BOT2_PORT:产品经理" \
        "BOT3_PORT:研发" \
        "BOT4_PORT:验证" \
        "BOT5_PORT:客服"; do
        var="${spec%%:*}"
        label="${spec#*:}"
        eval "preferred=\${$var}"
        case "$preferred" in
            ''|*[!0-9]*)
                log_error "Invalid preferred port for ${label}: ${preferred}"
                return 1
                ;;
        esac
        if [ "$preferred" -lt 1 ] || [ "$preferred" -gt 65535 ]; then
            log_error "Preferred port for ${label} out of range (1..65535): ${preferred}"
            return 1
        fi
        port="$preferred"

        while :; do
            if [ "$port" -gt 65535 ]; then
                log_error "No available port found for ${label} starting at ${preferred} (exceeded 65535)"
                return 1
            fi
            if bcs_port_already_assigned "$port"; then
                port=$((port + 1))
                continue
            fi
            probe_rc=0
            bcs_port_is_occupied "$port" || probe_rc=$?
            if [ "$probe_rc" -eq 1 ]; then
                break
            elif [ "$probe_rc" -eq 0 ]; then
                port=$((port + 1))
            else
                log_error "Aborting automatic port assignment for ${label}: port ${port} probe failed (exit=${probe_rc})"
                return 1
            fi
        done

        if [ "$port" != "$preferred" ]; then
            log_warn "${label} port ${preferred} is in use; using ${port} because BCS_BOT_PORT_AUTO=1"
        fi

        eval "$var=$port"
        _BCS_ASSIGNED_BOT_PORTS="${_BCS_ASSIGNED_BOT_PORTS} ${port}"
    done

    bcs_save_bot_ports
}

# Setup BCN plugin (OpenClaw <-> BCS connector)
setup_bcn_plugin() {
    log_info "Setting up BCN plugin (openclaw-channel-bcn)..."

    local mode
    mode="$(bcn_plugin_mode)" || return 1

    local extensions_dir="${OPENCLAW_EXTENSIONS_ROOT:-${HOME}/.openclaw/extensions}"
    local plugin_link="${extensions_dir}/openclaw-channel-bcn"
    local replace_link="${OPENCLAW_EXTENSIONS_REPLACE_LINKS:-0}"

    if [ "$mode" = "npm" ]; then
        local plugin_target
        plugin_target="$(bcn_plugin_ensure_npm)" || return 1
        # Native install may already sit at the link path; avoid self-linking.
        if [ "$plugin_target" = "$plugin_link" ]; then
            log_info "BCN plugin installed at ${plugin_link}"
            return 0
        fi
        ensure_bcn_symlink "$plugin_target" "$plugin_link" "$replace_link"
        return $?
    fi

    # ---- source mode (build from the in-repo tree) ----
    local plugin_src="${PROJECT_ROOT}/apps/bcs/crates/plugins/openclaw-channel-bcn"

    if [ -d "${plugin_src}" ]; then
        if [ -f "${plugin_src}/dist/esm/index.js" ] && [ -d "${plugin_src}/node_modules" ]; then
            log_info "BCN plugin already built, skipping"
        else
            if ! check_command npm; then
                log_error "npm not found. Install Node.js 22+ with npm before building BCN plugin."
                return 1
            fi

            local work
            work="$(mktemp -d -t openclaw-bcn-build.XXXXXX)"
            log_info "Building BCN plugin with npm in isolated temp dir..."
            log_info "BCN plugin source: ${plugin_src}"
            log_info "Temporary build dir: ${work}"
            log_info "Will replace: ${plugin_src}/dist"
            log_info "Will replace: ${plugin_src}/node_modules"

            if ! cp -R "${plugin_src}/." "${work}/"; then
                rm -rf "${work}"
                log_error "Failed to copy BCN plugin source to temp dir"
                return 1
            fi

            # The dev tree this build needs is 2051 packages / 348 MB / 56k
            # files (.npmrc pins install-strategy=nested, so nothing dedupes).
            # Only `ws` ships, so the tree has to be reduced before it is copied
            # back — but `npm prune --omit=dev` reduces it by reconciling that
            # whole tree, which takes ~7m (measured: 423s, and the same
            # "up to date in 7m" line appears in CI run 33837445531). Deleting
            # node_modules and reinstalling prod-only lands the same shipped
            # tree in 4s — `ws` and nothing else, where prune also left a few
            # empty scope dirs behind — because it resolves one package
            # instead of 2051.
            # --no-audit/--no-fund drop two registry round-trips whose output
            # nobody reads out of a throwaway build dir.
            if (
                cd "${work}" &&
                    npm install --registry="${NPM_REGISTRY_URL}" --no-audit --no-fund &&
                    npm run build &&
                    rm -rf "${work}/node_modules" &&
                    npm install --omit=dev --registry="${NPM_REGISTRY_URL}" --no-audit --no-fund
            ); then
                rm -rf "${plugin_src}/dist" "${plugin_src}/node_modules"
                if ! cp -R "${work}/dist" "${work}/node_modules" "${plugin_src}/"; then
                    rm -rf "${work}"
                    log_error "Failed to copy built BCN plugin artifacts back to source tree"
                    return 1
                fi
                rm -rf "${work}"
            else
                rm -rf "${work}"
                log_error "Failed to build BCN plugin"
                return 1
            fi
        fi
    fi

    if [ ! -d "${plugin_src}" ]; then
        log_warn "BCN plugin source not found at ${plugin_src}, skipping symlink setup"
        log_warn "Per-bot OpenClaw processes will not auto-connect to BCS without the BCN plugin"
        return 0
    fi

    ensure_bcn_symlink "$plugin_src" "$plugin_link" "$replace_link"
    return $?
}

# Wait for BCS health endpoint
wait_for_bcs_health() {
    local max_wait="${1:-60}"
    for _ in $(seq 1 "$max_wait"); do
        if bcs_health_ready; then
            return 0
        fi
        sleep 1
    done
    return 1
}

print_bcs_log_excerpt() {
    local log_file="$1"
    local lines="${2:-40}"

    if [ ! -f "$log_file" ]; then
        log_error "Log file not found: ${log_file}"
        return 0
    fi

    log_error "Recent log excerpt (${log_file}):"
    tail -n "$lines" "$log_file" 2>/dev/null | while IFS= read -r line; do
        log_error "  ${line}"
    done
}

print_bcs_port_owners() {
    local ports="$1"

    if ! command -v lsof >/dev/null 2>&1; then
        return 0
    fi

    local any_owner=false
    local port
    for port in $ports; do
        local owners
        owners="$(lsof -nP -iTCP:"$port" -sTCP:LISTEN 2>/dev/null | awk -v port="$port" 'NR > 1 {print "port " port ": " $1 " PID=" $2}' | sort -u)"
        if [ -n "$owners" ]; then
            if [ "$any_owner" = false ]; then
                log_error "Current port owners:"
                any_owner=true
            fi
            printf '%s\n' "$owners" | while IFS= read -r line; do
                log_error "  ${line}"
            done
        fi
    done
}

diagnose_bcs_local_stack_failure() {
    local log_file="${1:-${BCS_BOTS_STACK_LOG}}"
    local clean_log
    clean_log="$(mktemp -t bcs-stack-diagnostic.XXXXXX 2>/dev/null || true)"

    if [ ! -f "$log_file" ]; then
        log_error "BCS local stack log not found: ${log_file}"
        return 0
    fi
    if [ -z "$clean_log" ]; then
        print_bcs_log_excerpt "$log_file" 40
        return 0
    fi

    if command -v perl >/dev/null 2>&1; then
        perl -pe 's/\e\[[0-9;]*[A-Za-z]//g' "$log_file" > "$clean_log" 2>/dev/null || cp "$log_file" "$clean_log"
    else
        cp "$log_file" "$clean_log"
    fi

    local port_conflicts
    port_conflicts="$(grep -E 'port [0-9]+ is already in use' "$clean_log" || true)"
    if [ -n "$port_conflicts" ]; then
        log_error "Root cause: required 5bot OpenClaw ports are already occupied."
        printf '%s\n' "$port_conflicts" | sed -E 's/^[[:space:]]*[^[:space:]]+[[:space:]]*//' | while IFS= read -r line; do
            log_error "  ${line}"
        done
        print_bcs_port_owners "30001 30011 30021 30031 30041"
        log_error "Solution: stop the existing 5bot/OpenClaw processes, then rerun $(singlebox_cmd start bots)."
        log_error "  First try: $(singlebox_cmd stop bots)"
        log_error "  If the listed PIDs are stale or from another checkout, stop that checkout or kill those PIDs explicitly."
        rm -f "$clean_log"
        return 0
    fi

    if grep -q 'profile exists but does not match this singlebox local stack' "$clean_log"; then
        log_error "Root cause: existing OpenClaw bot profiles belong to another local stack."
        grep -E 'profile exists but does not match this singlebox local stack|Expected port=' "$clean_log" | while IFS= read -r line; do
            log_error "  ${line}"
        done
        log_error "Solution: prefer an isolated stack: ./singlebox/singlebox.sh --standalone restart all"
        log_error "  If those bot profiles and local BCS DB are disposable, reset them together with: $(singlebox_cmd clean bcs_bots)"
        log_error "  Then rerun: $(singlebox_cmd restart all)"
        rm -f "$clean_log"
        return 0
    fi

    if grep -q 'No config file found' "$clean_log"; then
        log_error "Root cause: BCS did not receive a generated local config file."
        log_error "Solution: rerun $(singlebox_cmd setup bcs), then rerun ./singlebox/singlebox.sh $(singlebox_mode_option)."
        print_bcs_log_excerpt "$clean_log" 20
        rm -f "$clean_log"
        return 0
    fi

    if grep -q 'openclaw command not found' "$clean_log"; then
        log_error "Root cause: openclaw command is not available in PATH."
        log_error "Solution: run ./singlebox/singlebox.sh install-tools, then rerun ./singlebox/singlebox.sh $(singlebox_mode_option)."
        print_bcs_log_excerpt "$clean_log" 20
        rm -f "$clean_log"
        return 0
    fi

    if grep -q 'BCS server failed to start' "$clean_log"; then
        log_error "Root cause: BCS process did not pass /health before timeout."
        log_error "Solution: inspect the BCS server log below, fix the first panic/error, then rerun $(singlebox_cmd start bcs_bots)."
        print_bcs_log_excerpt "${BCS_DIR}/bcs_bots_test_dir/logs/bcs.log" 60
        rm -f "$clean_log"
        return 0
    fi

    if grep -q 'OpenClaw .* failed to start' "$clean_log"; then
        log_error "Root cause: one or more local OpenClaw bot gateways did not pass /health before timeout."
        log_error "Solution: inspect the named bot log under ${BCS_DIR}/bcs_bots_test_dir/logs/, fix the first startup error, then rerun $(singlebox_cmd start bots)."
        print_bcs_log_excerpt "$clean_log" 60
        rm -f "$clean_log"
        return 0
    fi

    print_bcs_log_excerpt "$clean_log" 60
    rm -f "$clean_log"
}

# Wait for all 5 local OpenClaw bots to become ready
wait_for_bcs_local_bots_ready() {
    local max_wait="${1:-120}"
    local bot_specs=(
        "CEO:${BOT1_PORT}:ceo"
        "产品经理:${BOT2_PORT}:product-manager"
        "研发:${BOT3_PORT}:engineering"
        "验证:${BOT4_PORT}:verification"
        "客服:${BOT5_PORT}:customer-service"
    )

    local elapsed=0
    local missing=""
    while [ "$elapsed" -lt "$max_wait" ]; do
        local all_ready=true
        missing=""

        local spec
        for spec in "${bot_specs[@]}"; do
            local name="${spec%%:*}"
            local rest="${spec#*:}"
            local port="${rest%%:*}"
            local profile="${rest#*:}"
            local session_file
            session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"

            if ! port_is_listening "$port"; then
                all_ready=false
                missing="${missing}${name}:port ${port}; "
                continue
            fi

            if ! session_has_token "$session_file"; then
                all_ready=false
                missing="${missing}${name}:token; "
            fi
        done

        if [ "$all_ready" = true ]; then
            return 0
        fi

        if [ "$elapsed" -eq 0 ] || [ $((elapsed % 10)) -eq 0 ]; then
            log_info "Waiting for 5 local OpenClaw bots to become ready: ${missing}"
        fi

        sleep 1
        elapsed=$((elapsed + 1))
    done

    log_warn "5 local OpenClaw bots not ready after ${max_wait}s: ${missing}"
    return 1
}

# Retry onboard for the 5-local-bot stack
run_bcs_local_bots_onboard_with_retry() {
    local stack_script="$1"
    local max_attempts="${BCS_LOCAL_ONBOARD_RETRIES:-3}"
    local ready_timeout="${BCS_LOCAL_BOTS_READY_TIMEOUT:-120}"
    local attempt=1

    case "$max_attempts" in
        ''|*[!0-9]*|0) max_attempts=3 ;;
    esac
    case "$ready_timeout" in
        ''|*[!0-9]*|0) ready_timeout=120 ;;
    esac

    while [ "$attempt" -le "$max_attempts" ]; do
        if wait_for_bcs_local_bots_ready "$ready_timeout"; then
            log_info "Onboarding 5 local OpenClaw bots (attempt ${attempt}/${max_attempts})..."
            if BCS_PORT="${BCS_PORT}" \
                BCS_API_BASE_URL="http://127.0.0.1:${BCS_PORT}" \
                BCS_BOT_PORTS_FILE="${BCS_BOT_PORTS_FILE}" \
                BOT1_PORT="${BOT1_PORT}" \
                BOT2_PORT="${BOT2_PORT}" \
                BOT3_PORT="${BOT3_PORT}" \
                BOT4_PORT="${BOT4_PORT}" \
                BOT5_PORT="${BOT5_PORT}" \
                BCS_AUTH_MOCK="${BCS_AUTH_MOCK}" \
                BCS_MOCK_USER_ID="${BCS_MOCK_USER_ID}" \
                BCS_MOCK_USER_NICK_NAME="${BCS_MOCK_USER_NICK_NAME}" \
                BCS_MOCK_USER_CHANNEL="${BCS_MOCK_USER_CHANNEL}" \
                OPENCLAW_PROFILE_ROOT="${OPENCLAW_PROFILE_ROOT:-}" \
                OPENCLAW_PROFILE_PREFIX="${OPENCLAW_PROFILE_PREFIX-.openclaw-}" \
                OPENCLAW_WORKSPACE_ROOT="${OPENCLAW_WORKSPACE_ROOT:-}" \
                OPENCLAW_WORKSPACE_LAYOUT="${OPENCLAW_WORKSPACE_LAYOUT:-}" \
                OPENCLAW_EXTENSIONS_ROOT="${OPENCLAW_EXTENSIONS_ROOT:-}" \
                OPENCLAW_LOG_ROOT="${OPENCLAW_LOG_ROOT:-}" \
                SINGLEBOX_MODE="${SINGLEBOX_MODE:-local}" \
                bash "$stack_script" onboard >> "${BCS_BOTS_STACK_LOG}" 2>&1; then
                return 0
            fi
            log_warn "5 local OpenClaw bots onboard attempt ${attempt}/${max_attempts} failed"
        else
            log_warn "5 local OpenClaw bots were not ready before onboard attempt ${attempt}/${max_attempts}"
        fi

        if [ "$attempt" -ge "$max_attempts" ]; then
            break
        fi

        log_info "Retrying 5 local OpenClaw bots onboard..."
        sleep 3
        attempt=$((attempt + 1))
    done

    return 1
}

# Onboard default OpenClaw to BCS if connected
onboard_default_openclaw_if_connected() {
    local session_file="${OPENCLAW_CONFIG_DIR}/.bcs/session.json"
    if [ ! -f "$session_file" ]; then
        log_warn "Default OpenClaw BCS session not found: ${session_file}; skipping default OpenClaw onboard"
        return 0
    fi

    local bcs_cli; bcs_cli="$(bcs_cli_path)"
    if [ ! -x "$bcs_cli" ]; then
        log_warn "bcs-cli not found or not executable: ${bcs_cli}; skipping default OpenClaw onboard"
        return 0
    fi

    log_info "Onboarding default OpenClaw to local BCS..."
    BOT_DATA_DIR="${OPENCLAW_CONFIG_DIR}" "$bcs_cli" --url "http://localhost:${BCS_PORT}" onboard \
        --name "${BCS_LOCAL_OPENCLAW_NAME:-OpenClaw Local}" \
        --summary "${BCS_LOCAL_OPENCLAW_SUMMARY:-Local default OpenClaw gateway}" \
        --domains "${BCS_LOCAL_OPENCLAW_DOMAINS:-local,openclaw}" \
        --skills "${BCS_LOCAL_OPENCLAW_SKILLS:-openclaw}" \
        --scopes "${BCS_LOCAL_OPENCLAW_SCOPES:-local}" \
        && log_info "Default OpenClaw onboarded" \
        || log_warn "Default OpenClaw onboard failed; continuing"
}

# Start BCS as a bare binary (dev mode)
start_bcs_binary() {
    mkdir -p "${LOG_DIR}"
    ensure_local_no_proxy

    # A local stack verifies and signs with the same Principal key. Resolve the
    # two aliases before touching the service port or generating runtime config,
    # so a conflicting pair fails without side effects.
    if [ "${BCS_SERVER_ENV}" = "local" ]; then
        if [ "${SERVER_ENV:-local}" = "local" ]; then
            singlebox_resolve_local_principal_env || return $?
        else
            # A separately configured non-local Gateway must not inherit a
            # development key from a local BCS instance.
            bcs_resolve_local_principal_env || return $?
        fi
    fi

    stop_port_processes_if_owned "${BCS_PORT}" "${PROJECT_ROOT}" "existing BCS" "$(bcs_process_cmd_pattern)" || return 1
    local bcs_port_rc=0
    port_is_listening "${BCS_PORT}" || bcs_port_rc=$?
    if [ "$bcs_port_rc" -ne 1 ]; then
        if [ "$bcs_port_rc" -eq 0 ]; then
            log_error "BCS port ${BCS_PORT} is already in use by a process outside this checkout. Stop it manually or override BCS_PORT."
        else
            log_error "Cannot verify BCS port ${BCS_PORT} is free before starting (probe exit=${bcs_port_rc})."
        fi
        return 1
    fi

    log_info "Starting BCS service (SERVER_ENV=${BCS_SERVER_ENV})..."

    if ! check_directory_exists "${BCS_DIR}" "bcs"; then
        return 1
    fi

    # Binary should have been built by bcs_setup; refuse to start if missing
    if ! check_bcs_binary; then
        log_error "BCS binary not found. Run: singlebox.sh setup bcs"
        return 1
    fi

    prepare_bcs_runtime_config || return 1

    cd "${BCS_DIR}"

    # Set environment variables
    load_frontend_bcs_mock_env
    local bcs_config_dir="${BCS_CONFIG_DIR}"
    local bcs_config_file
    bcs_config_file="$(resolve_bcs_config_file "${bcs_config_dir}")"
    export BCS_DATA_DIR="${BCS_DATA_DIR:-${DEP_DIR}/bcs_data}"
    export BCS_CONFIG_DIR="${bcs_config_dir}"
    export MOLTIS_BCS_CONFIG="${bcs_config_file}"
    export BCS_API_BASE_URL="http://127.0.0.1:${BCS_PORT}"
    export RUST_LOG="${RUST_LOG:-info}"
    export MOLTIS_BCS_URL="http://localhost:${BCS_PORT}"
    export BCS_AUTH_MOCK="${BCS_AUTH_MOCK:-1}"
    export BCS_MOCK_USER_ID="${BCS_MOCK_USER_ID:-001}"
    export BCS_MOCK_USER_NICK_NAME="${BCS_MOCK_USER_NICK_NAME:-admin}"
    export BCS_MOCK_USER_CHANNEL="${BCS_MOCK_USER_CHANNEL:-mock}"
    if [ "${BCS_SERVER_ENV}" = "local" ]; then
        export BCS_SECRET_BCN_GROUP_SESSION_WS_JWT="${BCS_SECRET_BCN_GROUP_SESSION_WS_JWT:-local-only-bcn-group-session-ws-jwt-signing-key}"
    fi
    if [ "${BCS_AUTH_MOCK}" = "1" ] && [ -z "${BCS_MOCK_USER_ID}" ]; then
        log_warn "BCS_AUTH_MOCK=1 but BCS_MOCK_USER_ID is empty; caller identity mock is disabled until configured."
    fi

    # Create data directory
    mkdir -p "${BCS_DATA_DIR}"

    # Start BCS service
    local bcs_bin="${BCS_BIN:-./target/debug/bcs}"
    # Pass the directory explicitly as well as exporting BCS_CONFIG_DIR.  The
    # CLI flag avoids an inherited-environment ambiguity when this launcher is
    # itself called from another service group.
    SERVER_ENV="${BCS_SERVER_ENV}" start_in_detached_session "$bcs_bin" --config-dir "${bcs_config_dir}" >> "${BCS_LOG}" 2>&1 &
    local bcs_pid=$!

    # Verify process started successfully
    local waited=0
    while [ "$waited" -lt 60 ]; do
        if bcs_health_ready; then
            bcs_record_instance_meta "$bcs_pid" "${BCS_PORT}" "${bcs_config_dir}" "${BCS_DATA_DIR}"
            log_info "BCS started successfully (PID: $bcs_pid) on port ${BCS_PORT}"
            return 0
        fi

        if ! kill -0 "$bcs_pid" 2>/dev/null; then
            break
        fi

        sleep 1
        waited=$((waited + 1))
    done

    log_error "Failed to start BCS. Check logs at ${BCS_LOG}"
    print_bcs_log_excerpt "${BCS_LOG}" 60
    return 1
}

bcs_setup() {
    log_info "Setting up BCS (Bot Coordination Service)..."

    if ! check_directory_exists "${BCS_DIR}" "bcs"; then
        return 1
    fi

    # The prebuild owns panel assets; do not race npm/dist writes during setup.
    if [ -z "${BCS_COVERAGE_PREBUILD_STATUS:-}" ]; then
        build_bcs_panel_asset || return 1
    fi

    # The coverage stack (--with-bcs-coverage) builds and runs its own
    # LLVM-instrumented bcs/bcs-cli under target/cov-e2e and exports
    # BCS_BIN/BCS_CLI_BIN, so the target/debug binaries built here would go
    # unused. Callers that only start that stack set BCS_SKIP_DEBUG_BUILD=1
    # to save a full cargo build (~2 minutes in CI).
    if [ "${BCS_SKIP_DEBUG_BUILD:-0}" = "1" ]; then
        log_info "Skipping BCS debug build (BCS_SKIP_DEBUG_BUILD=1)"
    elif bcs_binaries_stale; then
        log_info "BCS build needed: ${BCS_BUILD_REASON}"
        build_bcs || return 1
        build_bcs_panel_asset || return 1
    else
        log_info "BCS binaries are up to date"
    fi

    log_info "BCS setup complete"
}

bcs_start() {
    if type -t wait_bcs_coverage_prebuild >/dev/null; then
        wait_bcs_coverage_prebuild || return 1
    fi
    resolve_bcs_server_env

    # Auth mock defaults (only for local mode without remote auth cookies)
    if [ "$BCS_SERVER_ENV" = "local" ]; then
        export BCS_AUTH_MOCK="${BCS_AUTH_MOCK:-1}"
        export BCS_MOCK_USER_ID="${BCS_MOCK_USER_ID:-001}"
        export BCS_MOCK_USER_NICK_NAME="${BCS_MOCK_USER_NICK_NAME:-admin}"
    fi

    start_bcs_binary
}

bcs_process_cmd_pattern() {
    local bin_name
    bin_name="$(basename "${BCS_BIN:-bcs}")"
    if [ -n "$bin_name" ] && [ "$bin_name" != "bcs" ]; then
        local escaped
        escaped="$(printf '%s' "$bin_name" | sed 's/[.[\\*^$()+?{|]/\\&/g')"
        printf '^[[:space:]]*([^[:space:]]*/)?(bcs|%s)([[:space:]]|$)\n' "$escaped"
    else
        printf '^[[:space:]]*([^[:space:]]*/)?bcs([[:space:]]|$)\n'
    fi
}

bcs_cleanup_trusted_root() {
    if [ "${STANDALONE_MODE:-false}" = true ] && [ -n "${STANDALONE_RUNTIME_DIR:-}" ]; then
        printf '%s\n' "${STANDALONE_RUNTIME_DIR}"
    else
        printf '%s\n' "${DEP_DIR:-}"
    fi
}

_bcs_extract_process_env_var() {
    local pid="$1" var_name="$2"
    if [ -r "/proc/${pid}/environ" ]; then
        tr '\0' '\n' < "/proc/${pid}/environ" 2>/dev/null | sed -n "s/^${var_name}=//p" | head -1
        return 0
    fi
    if [ "$(uname -s)" = Darwin ]; then
        ps eww -p "$pid" -o command= 2>/dev/null |
            awk -v key="${var_name}=" '
                {
                    s = " " $0 " "
                    pos = index(s, " " key)
                    if (pos > 0) {
                        rest = substr(s, pos + 1 + length(key))
                        sub(/[[:space:]].*$/, "", rest)
                        print rest
                        exit 0
                    }
                }'
    fi
}

_bcs_extract_process_config_dir() {
    local pid="$1" val=""
    if [ -r "/proc/${pid}/cmdline" ]; then
        local argv=() arg="" argc idx=0
        while IFS= read -r -d '' arg; do
            argv+=("$arg")
        done < "/proc/${pid}/cmdline"
        [ -n "$arg" ] && argv+=("$arg")
        argc="${#argv[@]}"
        while [ "$idx" -lt "$argc" ]; do
            case "${argv[$idx]}" in
                --config-dir)
                    idx=$((idx + 1))
                    if [ "$idx" -lt "$argc" ]; then
                        val="${argv[$idx]}"
                    fi
                    break
                    ;;
                --config-dir=*)
                    val="${argv[$idx]#--config-dir=}"
                    break
                    ;;
            esac
            idx=$((idx + 1))
        done
    else
        local cmd
        cmd="$(ps -ww -p "$pid" -o command= 2>/dev/null || true)"
        if [ -n "$cmd" ]; then
            val="$(printf '%s\n' "$cmd" | awk '
                {
                    for (i = 1; i <= NF; i++) {
                        if ($i == "--config-dir" && i < NF) { print $(i + 1); exit }
                        if (index($i, "--config-dir=") == 1) { print substr($i, 14); exit }
                    }
                }')"
        fi
    fi
    if [ -z "$val" ]; then
        val="$(_bcs_extract_process_env_var "$pid" "BCS_CONFIG_DIR")"
    fi
    printf '%s\n' "$val"
}

_bcs_canonical_proc_path() {
    local target="$1" pid="$2" proc_cwd=""
    [ -n "$target" ] || return 1
    case "$target" in
        /*) ;;
        *)
            proc_cwd="$(process_cwd "$pid" 2>/dev/null || true)"
            if [ -n "$proc_cwd" ]; then
                target="${proc_cwd%/}/${target}"
            fi
            ;;
    esac
    canonical_dir "$target"
}

_bcs_trim_ws() {
    local s="$1"
    s="${s#"${s%%[![:space:]]*}"}"
    s="${s%"${s##*[![:space:]]}"}"
    printf '%s' "$s"
}

_bcs_process_start_time() {
    local pid="$1" raw=""
    [ -n "$pid" ] || return 1
    raw="$(ps -p "$pid" -o lstart= 2>/dev/null || true)"
    _bcs_trim_ws "$raw"
}

_bcs_instance_meta_file() {
    local data_dir="${1:-${BCS_DATA_DIR:-${DEP_DIR}/bcs_data}}"
    printf '%s/.bcs-instance.meta\n' "${data_dir%/}"
}

bcs_record_instance_meta() {
    local fallback_pid="$1" port="$2" config_dir="$3" data_dir="$4"
    [ -n "$data_dir" ] || return 0
    local actual_pid="$fallback_pid" listener_pids="" start_time="" canon_cfg="" canon_data="" meta_file tmp_file
    if [ -n "$port" ] && command -v lsof >/dev/null 2>&1; then
        listener_pids="$(lsof -w -nP -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)"
        if [ -n "$listener_pids" ]; then
            actual_pid="$(printf '%s\n' "$listener_pids" | head -1)"
        fi
    fi
    start_time="$(_bcs_process_start_time "$actual_pid")"
    canon_cfg="$(canonical_dir "$config_dir")"
    canon_data="$(canonical_dir "$data_dir")"
    meta_file="$(_bcs_instance_meta_file "$data_dir")"
    mkdir -p "$data_dir" 2>/dev/null || return 0
    tmp_file="${meta_file}.tmp.$$"
    {
        printf 'PID=%s\n' "$actual_pid"
        printf 'START_TIME=%s\n' "$start_time"
        printf 'PORT=%s\n' "$port"
        printf 'CONFIG_DIR=%s\n' "$canon_cfg"
        printf 'DATA_DIR=%s\n' "$canon_data"
    } > "$tmp_file" 2>/dev/null && mv -f "$tmp_file" "$meta_file" 2>/dev/null || rm -f "$tmp_file" 2>/dev/null || true
}

bcs_process_matches_instance() {
    local pid="$1" require_verified="${2:-false}" alt_cfg="${3:-}"
    local expected_cfg expected_data proc_cfg proc_data canon_cfg canon_data canon_alt="" verified=false

    expected_cfg="$(canonical_dir "$(bcs_effective_config_dir)")"
    expected_data="$(canonical_dir "${BCS_DATA_DIR:-${DEP_DIR}/bcs_data}")"
    [ -n "$alt_cfg" ] && canon_alt="$(canonical_dir "$alt_cfg")"

    proc_cfg="$(_bcs_extract_process_config_dir "$pid")"
    proc_data="$(_bcs_extract_process_env_var "$pid" "BCS_DATA_DIR")"

    if [ -n "$proc_cfg" ]; then
        canon_cfg="$(_bcs_canonical_proc_path "$proc_cfg" "$pid")"
        if [ "$canon_cfg" != "$expected_cfg" ] && { [ -z "$canon_alt" ] || [ "$canon_cfg" != "$canon_alt" ]; }; then
            log_error "Refusing to stop BCS PID ${pid}: process config dir (${canon_cfg}) does not match this instance (${expected_cfg})"
            return 1
        fi
        verified=true
    fi

    if [ -n "$proc_data" ]; then
        canon_data="$(_bcs_canonical_proc_path "$proc_data" "$pid")"
        if [ "$canon_data" != "$expected_data" ]; then
            log_error "Refusing to stop BCS PID ${pid}: process data dir (${canon_data}) does not match this instance (${expected_data})"
            return 1
        fi
        verified=true
    fi

    if [ "$require_verified" = true ] && [ "$verified" != true ]; then
        log_error "Refusing to stop BCS PID ${pid}: cannot verify config/data directory ownership for persisted port"
        return 1
    fi

    return 0
}

bcs_stop_port_processes_if_owned() {
    local port="$1" label="$2" policy="${3:-strict}" require_verified="${4:-false}" alt_cfg="${5:-}"
    local cmd_pattern pids="" pid probe_rc=0 stop_rc=0 cwd command
    cmd_pattern="$(bcs_process_cmd_pattern)"

    pids="$(port_listening_pids "$port")" || probe_rc=$?
    if [ "$probe_rc" -eq 1 ]; then
        return 0
    fi
    if [ "$probe_rc" -ne 0 ]; then
        return "$probe_rc"
    fi

    for pid in $pids; do
        if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
            continue
        fi
        cwd="$(process_cwd "$pid")"
        if [ -z "$cwd" ]; then
            log_error "Refusing to stop ${label} on port ${port} PID ${pid}: cannot verify process cwd"
            stop_rc=1
            continue
        fi
        if ! path_is_under_dir "$cwd" "${PROJECT_ROOT}"; then
            log_error "Refusing to stop ${label} on port ${port} PID ${pid}: process is outside current checkout (cwd=${cwd})"
            stop_rc=1
            continue
        fi
        command="$(process_command "$pid")"
        if ! [[ "$command" =~ $cmd_pattern ]]; then
            log_error "Refusing to stop ${label} on port ${port} PID ${pid}: command does not match expected service (${command:-unknown})"
            stop_rc=1
            continue
        fi
        if ! bcs_process_matches_instance "$pid" "$require_verified" "$alt_cfg"; then
            stop_rc=1
            continue
        fi
        terminate_process "$pid" "${label} on port ${port}"
    done

    [ "$policy" = strict ] || return 0
    return "$stop_rc"
}

bcs_stop() {
    log_info "Stopping BCS service..."
    mkdir -p "${LOG_DIR}" || return $?

    local rc=0
    bcs_stop_port_processes_if_owned "${BCS_PORT}" "BCS" strict false || rc=$?
    if [ "$rc" -eq 1 ]; then
        log_error "Owner: $(port_listener_summary "$BCS_PORT"). Stop it manually or use --bcs-port <port>."
    fi
    [ "$rc" -eq 0 ] || return "$rc"

    log_info "BCS stopped"
}

remove_owned_bcn_plugin_symlink() {
    local plugin_link="${OPENCLAW_EXTENSIONS_ROOT:-${HOME}/.openclaw/extensions}/openclaw-channel-bcn"
    local plugin_src="${PROJECT_ROOT}/apps/bcs/crates/plugins/openclaw-channel-bcn"
    local npm_dir
    npm_dir="$(bcn_plugin_resolve_npm_dir 2>/dev/null || true)"

    if [ ! -e "$plugin_link" ] && [ ! -L "$plugin_link" ]; then
        log_info "No BCN plugin symlink to remove: ${plugin_link}"
        return 0
    fi

    if [ ! -L "$plugin_link" ]; then
        log_info "BCN plugin link is not a symlink, keeping: ${plugin_link}"
        return 0
    fi

    local current_target
    current_target="$(readlink "$plugin_link")"
    if [ "$current_target" = "$plugin_src" ] || { [ -n "$npm_dir" ] && [ "$current_target" = "$npm_dir" ]; }; then
        rm -f "$plugin_link" || return 1
        log_info "Removed BCN plugin symlink: ${plugin_link}"
    else
        log_info "BCN plugin symlink points elsewhere, keeping: ${plugin_link} -> ${current_target}"
    fi
}

bcs_persisted_ports() {
    local effective_dir runtime_dir extra_dir dirs=() d file line port seen="" awk_rc
    effective_dir="$(bcs_effective_config_dir)"
    runtime_dir="${BCS_RUNTIME_CONFIG_DIR:-}"
    [ -n "$effective_dir" ] && dirs+=("$effective_dir")
    if [ -n "$runtime_dir" ] && [ "$runtime_dir" != "$effective_dir" ]; then
        dirs+=("$runtime_dir")
    fi
    for extra_dir in "$@"; do
        [ -n "$extra_dir" ] || continue
        local dup=false
        for d in "${dirs[@]+"${dirs[@]}"}"; do
            if [ "$d" = "$extra_dir" ]; then
                dup=true
                break
            fi
        done
        [ "$dup" = false ] && dirs+=("$extra_dir")
    done

    for d in "${dirs[@]+"${dirs[@]}"}"; do
        for file in "${d}/bcs-config.toml" "${d}/bcs-config-local.toml"; do
            if [ ! -e "$file" ] && [ ! -L "$file" ]; then
                continue
            fi
            if [ ! -f "$file" ] || [ -L "$file" ] || [ ! -r "$file" ]; then
                log_error "Refusing to clean BCS: unreadable or non-regular config file: ${file}"
                return 1
            fi
            awk_rc=0
            line="$(awk '
                /^[[:space:]]*\[/ { exit }
                /^[[:space:]]*port[[:space:]]*=/ { print; exit }
            ' "$file" 2>/dev/null)" || awk_rc=$?
            if [ "$awk_rc" -ne 0 ]; then
                log_error "Refusing to clean BCS: failed to read config file: ${file}"
                return 1
            fi
            if [ -z "$line" ]; then
                log_error "Refusing to clean BCS: missing top-level port in ${file}"
                return 1
            fi
            port="$(printf '%s\n' "$line" | sed -n 's/^[[:space:]]*port[[:space:]]*=[[:space:]]*\([0-9][0-9]*\)[[:space:]]*\(#.*\)\{0,1\}$/\1/p')"
            if [ -z "$port" ] || [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then
                log_error "Refusing to clean BCS: unreadable persisted port in ${file}: ${line}"
                return 1
            fi
            case " ${seen} " in
                *" ${port} "*) ;;
                *)
                    seen="${seen} ${port}"
                    printf '%s\n' "$port"
                    ;;
            esac
        done
    done
}

_bcs_verify_no_open_db_holders() {
    local bcs_data="$1" db_files=() f
    for f in "${bcs_data}/bcs.db" "${bcs_data}/bcs.db-wal" "${bcs_data}/bcs.db-shm"; do
        [ -e "$f" ] && db_files+=("$f")
    done
    [ "${#db_files[@]}" -gt 0 ] || return 0
    command -v lsof >/dev/null 2>&1 || return 0
    local err_file="" holders="" rc=0 err_msg=""
    err_file="$(mktemp "${TMPDIR:-/tmp}/bcs-db-lsof.XXXXXX" 2>/dev/null)" || {
        log_error "Refusing to clean BCS: cannot create temporary file for database holder check"
        return 1
    }
    holders="$(lsof -w -t -- "${db_files[@]}" 2>"$err_file")" || rc=$?
    err_msg="$(cat "$err_file" 2>/dev/null || true)"
    rm -f -- "$err_file"
    if [ "$rc" -eq 0 ] && [ -n "$holders" ]; then
        log_error "Refusing to clean BCS: database files in ${bcs_data} are still open by PID(s): $(printf '%s' "$holders" | tr '\n' ' ')"
        return 1
    fi
    if [ "$rc" -eq 1 ] && [ -z "$holders" ] && [ -z "$err_msg" ]; then
        return 0
    fi
    log_error "Refusing to clean BCS: failed to verify database file holders in ${bcs_data} (lsof exit=${rc}${err_msg:+; ${err_msg}})"
    return 1
}

bcs_stop_and_verify_clean_ports() {
    local check_db_holders="${1:-false}"
    local bcs_data="${BCS_DATA_DIR:-${DEP_DIR}/bcs_data}"
    local meta_file="" meta_pid="" meta_start="" meta_port="" meta_cfg="" meta_data="" line
    meta_file="$(_bcs_instance_meta_file "$bcs_data")"
    if [ -e "$meta_file" ] || [ -L "$meta_file" ]; then
        if [ ! -f "$meta_file" ] || [ -L "$meta_file" ] || [ ! -r "$meta_file" ]; then
            log_error "Refusing to clean BCS: unreadable or non-regular instance metadata: ${meta_file}"
            return 1
        fi
        while IFS= read -r line; do
            case "$line" in
                PID=*) meta_pid="${line#PID=}" ;;
                START_TIME=*) meta_start="${line#START_TIME=}" ;;
                PORT=*) meta_port="${line#PORT=}" ;;
                CONFIG_DIR=*) meta_cfg="${line#CONFIG_DIR=}" ;;
                DATA_DIR=*) meta_data="${line#DATA_DIR=}" ;;
            esac
        done < "$meta_file"
        case "$meta_port" in
            ''|*[!0-9]*)
                log_error "Refusing to clean BCS: corrupted PORT in ${meta_file}: ${meta_port}"
                return 1
                ;;
        esac
        if [ "$meta_port" -lt 1 ] || [ "$meta_port" -gt 65535 ]; then
            log_error "Refusing to clean BCS: out-of-range PORT in ${meta_file}: ${meta_port}"
            return 1
        fi
    fi

    local persisted_ports port seen=" ${BCS_PORT} "
    persisted_ports="$(bcs_persisted_ports "$meta_cfg")" || return 1
    if [ -n "$meta_port" ]; then
        persisted_ports="${persisted_ports:+${persisted_ports}$'\n'}${meta_port}"
    fi

    check_command lsof || { log_error "Cannot verify BCS shutdown on port ${BCS_PORT} without lsof"; return 1; }
    bcs_stop || return $?
    require_port_available_after_owned_stop "${BCS_PORT}" "BCS" "use --bcs-port <port>" || return 1

    while IFS= read -r port; do
        [ -n "$port" ] || continue
        case "$seen" in
            *" ${port} "*) continue ;;
        esac
        seen="${seen}${port} "
        log_info "Checking persisted BCS port ${port} before cleanup..."
        bcs_stop_port_processes_if_owned "${port}" "BCS" strict true "$meta_cfg" || return $?
        require_port_available_after_owned_stop "${port}" "BCS" "use --bcs-port ${port}" || return 1
    done <<< "$persisted_ports"

    if [ -n "$meta_pid" ] && [ -n "$meta_start" ]; then
        case "$meta_pid" in
            ''|*[!0-9]*) ;;
            *)
                local cur_start=""
                cur_start="$(_bcs_process_start_time "$meta_pid")"
                if [ -n "$cur_start" ] && [ "$cur_start" = "$meta_start" ]; then
                    log_error "Refusing to clean BCS: recorded instance PID ${meta_pid} using ${bcs_data} is still running"
                    return 1
                fi
                ;;
        esac
    fi

    if [ "$check_db_holders" = true ]; then
        _bcs_verify_no_open_db_holders "$bcs_data" || return 1
    fi
}

bcs_dir_allows_file_deletion() {
    local dir="$1" label="$2"
    shift 2
    if [ ! -e "$dir" ] && [ ! -L "$dir" ]; then
        return 0
    fi
    if [ ! -d "$dir" ]; then
        log_error "Refusing to clean ${label}: path is not a directory: ${dir}"
        return 1
    fi
    if [ ! -w "$dir" ] || [ ! -x "$dir" ]; then
        log_error "Refusing to clean ${label}: directory is not writable/searchable: ${dir}"
        return 1
    fi
    local target
    for target in "$@"; do
        if [ -d "${dir}/${target}" ] && [ ! -L "${dir}/${target}" ]; then
            log_error "Refusing to clean ${label}: expected file but found directory: ${dir}/${target}"
            return 1
        fi
    done
    local probe=""
    if ! probe="$(mktemp "${dir}/.bcs-clean-preflight.XXXXXX" 2>/dev/null)"; then
        log_error "Refusing to clean ${label}: directory is not writable (read-only filesystem or permission denied): ${dir}"
        return 1
    fi
    rm -f -- "$probe" || {
        log_error "Refusing to clean ${label}: failed to remove preflight probe in ${dir}"
        return 1
    }
}

bcs_clean_config() {
    log_info "Cleaning BCS generated runtime config..."

    local dir="${BCS_RUNTIME_CONFIG_DIR:-}"
    local trusted_root
    trusted_root="$(bcs_cleanup_trusted_root)"
    if ! path_is_safe_cleanup_target "$dir" "$trusted_root"; then
        log_error "Refusing to clean unsafe BCS runtime config directory: ${dir}"
        return 1
    fi
    bcs_dir_allows_file_deletion "$dir" "BCS runtime config directory" "bcs-config.toml" "bcs-config-local.toml" "catalog-labels.toml" || return 1

    bcs_stop_and_verify_clean_ports || return $?

    rm -f -- "$dir/bcs-config.toml" "$dir/bcs-config-local.toml" "$dir/catalog-labels.toml" || return $?
    log_info "BCS generated config cleaned; database preserved"
}

bcs_clean_preflight() {
    if [ -z "${BCS_DATA_DIR:-}" ] && [ -z "${DEP_DIR:-}" ]; then
        log_error "Refusing to clean unsafe BCS data directory"
        return 1
    fi
    local bcs_data="${BCS_DATA_DIR:-${DEP_DIR}/bcs_data}"
    local trusted_root
    trusted_root="$(bcs_cleanup_trusted_root)"
    if { [ -z "${BCS_DATA_DIR:-}" ] && [ "${DEP_DIR:-}" = / ]; } || \
       ! path_is_safe_cleanup_target "$bcs_data" "$trusted_root"; then
        log_error "Refusing to clean unsafe BCS data directory: ${bcs_data}"
        return 1
    fi

    local dir="${BCS_RUNTIME_CONFIG_DIR:-}"
    if ! path_is_safe_cleanup_target "$dir" "$trusted_root"; then
        log_error "Refusing to clean unsafe BCS runtime config directory: ${dir}"
        return 1
    fi

    bcs_dir_allows_file_deletion "$bcs_data" "BCS data directory" "bcs.db" "bcs.db-shm" "bcs.db-wal" ".bcs-instance.meta" || return 1
    bcs_dir_allows_file_deletion "$dir" "BCS runtime config directory" "bcs-config.toml" "bcs-config-local.toml" "catalog-labels.toml" || return 1

    bcs_stop_and_verify_clean_ports true || return $?
}

bcs_clean_delete_files() {
    local bcs_data="${BCS_DATA_DIR:-${DEP_DIR}/bcs_data}"
    local dir="${BCS_RUNTIME_CONFIG_DIR:-}"
    rm -f -- "${bcs_data}/bcs.db" "${bcs_data}/bcs.db-shm" "${bcs_data}/bcs.db-wal" "${bcs_data}/.bcs-instance.meta" || return $?
    rm -f -- "$dir/bcs-config.toml" "$dir/bcs-config-local.toml" "$dir/catalog-labels.toml" || return $?
    log_info "BCS local runtime data cleaned"
}

bcs_clean() {
    log_info "Cleaning BCS local runtime data..."
    bcs_clean_preflight || return $?
    bcs_clean_delete_files
}

bcs_status() {
    if bcs_health_ready; then
        local bcs_pid
        bcs_pid="$(lsof -tiTCP:"${BCS_PORT}" -sTCP:LISTEN 2>/dev/null | head -1)"
        echo "  BCS:       Running (PID: $bcs_pid, port: ${BCS_PORT})"
    else
        echo "  BCS:       Stopped"
    fi
}

bcs_ready() {
    wait_for_bcs_health 5
}

bcs_cargo_not_found_message() {
    if [ -x "${HOME}/.cargo/bin/cargo" ]; then
        printf 'cargo exists at %s but is not in PATH (required for building BCS). Run: source "%s"\n' \
            "${HOME}/.cargo/bin/cargo" \
            "${HOME}/.cargo/env"
    else
        printf "%s\n" "cargo not found (required for building BCS). Install: curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh"
    fi
}

bcs_prereqs() {
    local has_error=false

    echo -e "${CYAN}[bcs] Prerequisites${NC}"

    if [ "${BCS_SKIP_BUILD_PREREQS:-0}" = "1" ] && check_bcs_binary && check_bcs_cli_binary && check_bcs_admin_binary; then
        prereq_ok "BCS binaries already built; skipping cargo/protoc checks"
    else
        # Tool: Rust/Cargo
        if check_required_rust_toolchain; then
            prereq_ok "cargo: $(rustc --version 2>&1 | head -1)"
        else
            if check_rust_installed; then
                prereq_error "Rust/Cargo ${REQUIRED_RUST_TOOLCHAIN} is not available (required for building BCS). Run: ./singlebox/singlebox.sh install-tools"
            else
                prereq_error "$(bcs_cargo_not_found_message)"
            fi
            has_error=true
        fi

        # Tool: protoc
        if check_protobuf_installed; then
            prereq_ok "protoc: $(get_protobuf_version)"
        else
            prereq_error "protoc not found (required for building BCS). Install: brew install protobuf (macOS)"
            has_error=true
        fi
    fi

    if [ -f "${BCS_PANEL_ASSET_DIR}/package.json" ]; then
        if check_node_available; then
            prereq_ok "node: $(node --version 2>&1)"
        else
            prereq_error "Node.js >= 22 not found (required for BCS panel asset). Install: brew install node@22 (macOS)"
            has_error=true
        fi

        if check_command npm; then
            prereq_ok "npm: $(npm --version 2>&1)"
        else
            prereq_error "npm not found (required for BCS panel asset). Install Node.js 22+ with npm."
            has_error=true
        fi
    fi

    # Directory: BCS_DIR
    if [ -d "${BCS_DIR}" ]; then
        prereq_ok "directory: ${BCS_DIR}"
    else
        prereq_error "directory not found: ${BCS_DIR}"
        has_error=true
    fi

    # Port
    if check_port_available "${BCS_PORT}"; then
        prereq_ok "Port ${BCS_PORT} available"
    elif [ "${SINGLEBOX_COMMAND:-}" = "start" ] && bcs_port_has_healthy_server; then
        prereq_ok "Port ${BCS_PORT} already has a healthy BCS server; start will refresh the local BCS runtime"
    else
        if [ "${SINGLEBOX_COMMAND:-}" = "start" ]; then
            local listener suggested_port
            listener="$(port_listener_summary "${BCS_PORT}")"
            suggested_port="$(find_available_port_near "${BCS_PORT}" 100 || true)"
            if [ -z "$suggested_port" ]; then
                case "$BCS_PORT" in
                    ''|*[!0-9]*) suggested_port="${DEFAULT_BCS_PORT}" ;;
                    *) suggested_port="$((BCS_PORT + 1))" ;;
                esac
            fi

            if [ "${STANDALONE_MODE:-false}" = true ]; then
                prereq_error "BCS port ${BCS_PORT} is in use.
    Current listener: ${listener}
    Stop this module and retry:
      ./singlebox/singlebox.sh --standalone stop bcs
      ./singlebox/singlebox.sh --standalone
    Or choose another BCS port:
      ./singlebox/singlebox.sh --standalone --bcs-port ${suggested_port}"
                print_port_conflict_guidance "${BCS_PORT}" "${PROJECT_ROOT}" "BCS" "./singlebox/singlebox.sh --standalone stop bcs" "./singlebox/singlebox.sh --standalone --bcs-port ${suggested_port}"
            else
                prereq_error "BCS port ${BCS_PORT} is in use.
    Current listener: ${listener}
    Stop this module and retry:
      ./singlebox/singlebox.sh stop bcs
      ./singlebox/singlebox.sh start bcs
    Or choose another BCS port:
      ./singlebox/singlebox.sh --bcs-port ${suggested_port} start bcs"
                print_port_conflict_guidance "${BCS_PORT}" "${PROJECT_ROOT}" "BCS" "./singlebox/singlebox.sh stop bcs" "./singlebox/singlebox.sh --bcs-port ${suggested_port} start bcs"
            fi
            has_error=true
        else
            prereq_warn "Port ${BCS_PORT} is in use"
            print_port_conflict_guidance "${BCS_PORT}" "${PROJECT_ROOT}" "BCS" "$(singlebox_cmd stop bcs)" "set BCS_PORT=<free-port> in singlebox/.env.local" false
        fi
    fi

    if [ "$has_error" = true ]; then
        return 1
    fi
    return 0
}

bcs_help() {
    echo "bcs - BCS (Bot Coordination Service) (port ${BCS_PORT})"
}
