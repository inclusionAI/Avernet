# shellcheck shell=bash
# Sourced by ../start_bcs_bots.sh: BCS/OpenClaw process control and status commands.

start_bcs() {
    # Note: All info/pass/warn/fail output goes to stderr (>&2).
    info "Starting BCS server on port $BCS_PORT..." >&2

    # Check if BCS binary exists
    if [ ! -f "$BCS_BIN" ]; then
        fail "BCS binary not found at $BCS_BIN. Run 'cargo build' first." >&2
        return 1
    fi

    # Start BCS.
    # Default to local so this script uses file-backed SQLite (no remote deps).
    # Set SERVER_ENV=dev to use the remote storage/cache-backed setup.
    export SERVER_ENV="${SERVER_ENV:-local}"
    export RUST_LOG="${RUST_LOG:-info}"
    export BCS_DATA_DIR="${BCS_DATA_DIR:-$BOTS_BASE_DIR/data}"
    if [ "$SERVER_ENV" = "local" ]; then
        # Signer and verifier share one key; resolve both aliases before the
        # port cleanup or any child process can observe the environment.
        bcs_resolve_local_principal_env || return $?
        export BCS_SECRET_BCN_GROUP_SESSION_WS_JWT="${BCS_SECRET_BCN_GROUP_SESSION_WS_JWT:-local-only-bcn-group-session-ws-jwt-signing-key}"
    fi

    # Kill any existing BCS process on the port
    local existing_pid="" probe_rc=0
    existing_pid="$(port_pids "$BCS_PORT")" || probe_rc=$?
    if [ "$probe_rc" -gt 1 ]; then
        return 1
    fi
    if [ "$probe_rc" -eq 0 ] && [ -n "$existing_pid" ]; then
        stop_port_if_owned "$BCS_PORT" "existing BCS" "$(bcs_cmd_pattern)" >&2 || return 1
        probe_rc=0
        port_is_occupied "$BCS_PORT" || probe_rc=$?
        if [ "$probe_rc" -ne 1 ]; then
            if [ "$probe_rc" -eq 0 ]; then
                fail "BCS port $BCS_PORT is in use by a process outside this checkout. Stop it manually or use a different BCS_PORT." >&2
            fi
            return 1
        fi
    fi

    mkdir -p "$BCS_DATA_DIR"
    info "SERVER_ENV=$SERVER_ENV" >&2
    info "BCS_CONFIG_DIR=$BCS_CONFIG_DIR" >&2

    # ------------------------------------------------------------------------
    # Local Auth Mock (debug builds only) — see bcs-config-local.toml header.
    #
    # When `BCS_AUTH_MOCK=1` is set in the parent shell, inject a synthetic
    # BuserviceLoginUser into BCS so `auth::extract_user_identity` returns a
    # valid (staff_no, nick_name) pair without needing a real Buservice cookie.
    # This is the local-test path for onboard-time human-actor auto-registration.
    #
    # All three BCS_MOCK_* fall back to sensible defaults so a single
    # `export BCS_AUTH_MOCK=1` is enough; you can still override any of them
    # in the parent shell to test multi-user / different-channel scenarios.
    # ------------------------------------------------------------------------
    if [ "${BCS_AUTH_MOCK:-0}" = "1" ]; then
        export BCS_AUTH_MOCK=1
        export BCS_MOCK_USER_ID="${BCS_MOCK_USER_ID:-001}"
        export BCS_MOCK_USER_NICK_NAME="${BCS_MOCK_USER_NICK_NAME:-admin}"
        export BCS_MOCK_USER_CHANNEL="${BCS_MOCK_USER_CHANNEL:-mock}"
        warn "BCS_AUTH_MOCK enabled: user_id=$BCS_MOCK_USER_ID nick_name=$BCS_MOCK_USER_NICK_NAME channel=$BCS_MOCK_USER_CHANNEL" >&2
    fi

    if [ "$BCS_BOTS_DETACHED" = "1" ]; then
        nohup "$BCS_BIN" --config-dir "$BCS_CONFIG_DIR" > "$BCS_LOG" 2>&1 < /dev/null &
    else
        "$BCS_BIN" --config-dir "$BCS_CONFIG_DIR" &> "$BCS_LOG" &
    fi
    local pid=$!

    # Wait for BCS to be ready
    for i in $(seq 1 30); do
        if health_ready "$BCS_PORT"; then
            BCS_PID="$pid"
            pass "BCS server started on port $BCS_PORT (PID $pid)" >&2
            return 0
        fi
        sleep 1
    done

    fail "BCS server failed to start (check $BCS_LOG)" >&2
    return 1
}

ensure_existing_bcs() {
    if health_ready "$BCS_PORT"; then
        pass "Using existing BCS server on port $BCS_PORT"
        return 0
    fi

    fail "BCS is not running on port $BCS_PORT. Start BCS first, or use '$0 start'."
    return 1
}

# ============================================================================
# Start OpenClaw Gateway
# ============================================================================

start_openclaw() {
    local bot_id="$1"
    local profile="$2"
    local port="$3"
    local log_file="$4"
    local profile_source="${5:-$profile}"

    # Note: All info/pass/warn/fail output goes to stderr (>&2) because
    # this function's stdout is captured by the caller via $(start_openclaw ...).
    # Only the PID is echoed to stdout.
    info "Starting OpenClaw ($bot_id) on port $port with profile $profile..." >&2

    local profile_dir
    profile_dir="$(profile_dir_for "$profile")"
    local workspace_dir
    workspace_dir="$(workspace_dir_for "$bot_id" "$profile" "$profile_source")"
    local existing_pids="" probe_rc=0
    existing_pids="$(port_pids "$port")" || probe_rc=$?
    local bcs_cli_dir="$PROJECT_ROOT/target/debug"

    if [ "$probe_rc" -gt 1 ]; then
        echo ""
        return 1
    fi
    if [ "$probe_rc" -eq 0 ] && [ -n "$existing_pids" ]; then
        if bot_runtime_matches_local "$bot_id" "$profile" "$port" "$profile_source"; then
            pass "OpenClaw ($bot_id) already running on port $port with matching local profile/workspace; reusing it" >&2
            START_OPENCLAW_PID="$(echo "$existing_pids" | head -1)"
            openclaw_record_gateway_instance "$profile_dir" "$START_OPENCLAW_PID" "$port"
            echo "$START_OPENCLAW_PID"
            return 0
        fi

        fail "OpenClaw ($bot_id) port $port is in use by a non-matching process (PID: $(echo "$existing_pids" | tr '\n' ' ' | xargs))" >&2
        echo ""
        return 1
    fi

    # Run OpenClaw gateway in background.
    # Set explicit OpenClaw paths so each bot stores runtime state in its own profile dir.
    if [ "$BCS_BOTS_DETACHED" = "1" ]; then
        NODE_TLS_REJECT_UNAUTHORIZED=0 \
        BCS_IGNORE_CREDENTIALS=1 \
        OPENCLAW_GATEWAY_TOKEN="" \
        PATH="$bcs_cli_dir:$PATH" \
        BOT_DATA_DIR="$profile_dir" \
        BCS_API_BASE_URL="$BCS_API_BASE_URL" \
        OPENCLAW_DATA_DIR="$profile_dir" \
        OPENCLAW_STATE_DIR="$profile_dir" \
        OPENCLAW_CONFIG_PATH="$profile_dir/openclaw.json" \
        OPENCLAW_WORKSPACE_DIR="$workspace_dir" \
        nohup openclaw --profile "$profile" gateway run --port "$port" > "$log_file" 2>&1 < /dev/null &
    else
        NODE_TLS_REJECT_UNAUTHORIZED=0 \
        BCS_IGNORE_CREDENTIALS=1 \
        OPENCLAW_GATEWAY_TOKEN="" \
        PATH="$bcs_cli_dir:$PATH" \
        BOT_DATA_DIR="$profile_dir" \
        BCS_API_BASE_URL="$BCS_API_BASE_URL" \
        OPENCLAW_DATA_DIR="$profile_dir" \
        OPENCLAW_STATE_DIR="$profile_dir" \
        OPENCLAW_CONFIG_PATH="$profile_dir/openclaw.json" \
        OPENCLAW_WORKSPACE_DIR="$workspace_dir" \
        openclaw --profile "$profile" gateway run --port "$port" &> "$log_file" &
    fi
    local pid=$!

    # Wait for gateway to be ready
    for i in $(seq 1 30); do
        if health_ready "$port"; then
            START_OPENCLAW_PID="$pid"
            openclaw_record_gateway_instance "$profile_dir" "$pid" "$port"
            pass "OpenClaw ($bot_id) started on port $port (PID $pid)" >&2
            echo "$pid"
            return 0
        fi
        sleep 1
    done

    fail "OpenClaw ($bot_id) failed to start (check $log_file)" >&2
    echo ""
    return 1
}

# ============================================================================
# Stop All
# ============================================================================

stop_all() {
    local force="${1:-false}"

    info "Stopping BCS and all OpenClaw bots..."

    if [ "$force" = "true" ]; then
        # Kill by port
        local port pids probe_rc
        for port in $BCS_PORT $BOT1_PORT $BOT2_PORT $BOT3_PORT $BOT4_PORT $BOT5_PORT; do
            pids=""
            probe_rc=0
            pids="$(port_pids "$port")" || probe_rc=$?
            if [ "$probe_rc" -gt 1 ]; then
                return 1
            fi
            if [ "$probe_rc" -eq 0 ] && [ -n "$pids" ]; then
                info "Force stopping processes on port $port: $pids"
                echo "$pids" | xargs kill 2>/dev/null || true
                sleep 1
                echo "$pids" | xargs kill -9 2>/dev/null || true
            fi
        done

        info "Force stopping all openclaw gateway processes..."
        pkill -f "openclaw.*gateway" 2>/dev/null || true
        sleep 1
        pkill -9 -f "openclaw.*gateway" 2>/dev/null || true
        # Also kill bcs
        pkill -f "target/debug/bcs" 2>/dev/null || true
        pkill -f "target/release/bcs" 2>/dev/null || true
    else
        stop_port_if_owned "$BCS_PORT" "local BCS process" "$(bcs_cmd_pattern)" || return 1
        local spec port profile
        for spec in \
            "$BOT1_PORT:$BOT1_PROFILE" \
            "$BOT2_PORT:$BOT2_PROFILE" \
            "$BOT3_PORT:$BOT3_PROFILE" \
            "$BOT4_PORT:$BOT4_PROFILE" \
            "$BOT5_PORT:$BOT5_PROFILE"; do
            port="${spec%%:*}"
            profile="${spec#*:}"
            stop_port_if_owned "$port" "OpenClaw bot" "$(openclaw_cmd_pattern "$profile")" "$(profile_dir_for "$profile")" || return 1
        done
    fi

    pass "All processes stopped"
}

stop_bots() {
    local force="${1:-false}"
    local policy="${2:-strict}"

    info "Stopping OpenClaw bots..."

    local spec port profile pids probe_rc
    for spec in \
        "$BOT1_PORT:$BOT1_PROFILE" \
        "$BOT2_PORT:$BOT2_PROFILE" \
        "$BOT3_PORT:$BOT3_PROFILE" \
        "$BOT4_PORT:$BOT4_PROFILE" \
        "$BOT5_PORT:$BOT5_PROFILE"; do
        port="${spec%%:*}"
        profile="${spec#*:}"
        if [ "$force" = "true" ]; then
            pids=""
            probe_rc=0
            pids="$(port_pids "$port")" || probe_rc=$?
            if [ "$probe_rc" -gt 1 ]; then
                return 1
            fi
            if [ "$probe_rc" -eq 0 ] && [ -n "$pids" ]; then
                info "Force stopping OpenClaw bot process(es) on port $port: $pids"
                echo "$pids" | xargs kill 2>/dev/null || true
                sleep 1
                echo "$pids" | xargs kill -9 2>/dev/null || true
            fi
        else
            stop_port_if_owned "$port" "OpenClaw bot" "$(openclaw_cmd_pattern "$profile")" "$(profile_dir_for "$profile")" "$policy" || return 1
        fi
    done

    pass "OpenClaw bots stopped"
}

clean_bot_logs() {
    local id
    for id in "$BOT1_ID" "$BOT2_ID" "$BOT3_ID" "$BOT4_ID" "$BOT5_ID"; do
        rm -f -- "$LOG_DIR/$id.log" || return 1
    done
}

# ============================================================================
# Show Status
# ============================================================================

show_status() {
    echo ""
    info "Service Status:"

    # BCS Status
    if health_ready "$BCS_PORT"; then
        pass "BCS (port $BCS_PORT): running"
    else
        warn "BCS (port $BCS_PORT): not running"
    fi

    # Bot Status
    for bot_info in "$BOT1_ID:$BOT1_PORT:$BOT1_PROFILE" \
                    "$BOT2_ID:$BOT2_PORT:$BOT2_PROFILE" \
                    "$BOT3_ID:$BOT3_PORT:$BOT3_PROFILE" \
                    "$BOT4_ID:$BOT4_PORT:$BOT4_PROFILE" \
                    "$BOT5_ID:$BOT5_PORT:$BOT5_PROFILE"; do
        local bot_id="${bot_info%%:*}"
        local rest="${bot_info#*:}"
        local port="${rest%%:*}"
        local profile="${rest#*:}"
        local session_bot_uuid
        session_bot_uuid="$(session_bot_uuid_for "$profile")" || session_bot_uuid="unreadable"
        if health_ready "$port"; then
            pass "$bot_id (port $port, profile $profile, bot_uuid ${session_bot_uuid:-unassigned}): running"
        else
            warn "$bot_id (port $port, profile $profile, bot_uuid ${session_bot_uuid:-unassigned}): not running"
        fi
    done
    echo ""
}

# ============================================================================
# Get Bot Token
# ============================================================================

get_bot_token() {
    local profile="$1"
    local session_file
    session_file="$(bcs_session_file_for "$profile")"
    [ -f "$session_file" ] || return 0
    jq -r 'if (.token | type) == "string" then .token else empty end' "$session_file" 2>/dev/null | head -n 1
}
cmd_onboard() {
    info "Completing bot onboarding..."

    # Wait for bots to connect and get tokens
    info "Waiting for bots to connect to BCS..."
    sleep 5

    # Run a single bot's onboard + visibility set, capturing all output to a
    # temp file so parallel runs don't interleave.  Returns 0 on success.
    onboard_bot_quiet() {
        local bot_id="$1"
        local profile="$2"
        local summary="$3"
        local domains="$4"
        local skills="$5"
        local scopes="$6"
        local log_file="$7"

        {
            local token=""
            local onboard_attempt
            local onboard_output
            for onboard_attempt in 1 2; do
                token=""
                for i in $(seq 1 30); do
                    token=$(get_bot_token "$profile")
                    if [ -n "$token" ]; then
                        break
                    fi
                    if [ "$i" = "1" ]; then
                        warn "Token for $bot_id not found, waiting..."
                    fi
                    sleep 2
                done

                if [ -z "$token" ]; then
                    fail "Cannot find a fresh token for $bot_id. Make sure bot is connected to BCS."
                    return 1
                fi

                info "Onboarding $bot_id..."
                if onboard_output="$(
                    BOT_DATA_DIR="$(profile_dir_for "$profile")" \
                        "$BCS_CLI" onboard \
                            --token "$token" \
                            --name "$bot_id" \
                            --summary "$summary" \
                            --domains "$domains" \
                            --skills "$skills" \
                            --scopes "$scopes" 2>&1
                )"; then
                    printf '%s\n' "$onboard_output"
                    break
                fi

                printf '%s\n' "$onboard_output"
                if printf '%s\n' "$onboard_output" | grep -Eq 'valid bot token is required|401 Unauthorized'; then
                    fail "Token for $bot_id was rejected by BCS; refusing to clear session during onboard"
                    fail "Inspect the session or run $(bot_reset_hint) if you intend to reset bot identities"
                    return 1
                fi

                fail "Failed to onboard $bot_id"
                return 1
            done

            info "Setting visibility=public for $bot_id..."
            BOT_DATA_DIR="$(profile_dir_for "$profile")" \
                "$BCS_CLI" visibility set --value public || {
                fail "Failed to set visibility for $bot_id"
                return 1
            }
            pass "$bot_id onboarded & set public!"
        } > "$log_file" 2>&1
    }

    # Onboard bots in parallel — each one waits for its own token
    # independently and buffers output to a temp file so it won't
    # interleave with other bots.
    local onboard_pids=()
    local onboard_logs=()
    local bot_configs=(
        "$BOT1_ID:$BOT1_PROFILE:$BOT1_SUMMARY:$BOT1_DOMAINS:$BOT1_SKILLS:$BOT1_SCOPES"
        "$BOT2_ID:$BOT2_PROFILE:$BOT2_SUMMARY:$BOT2_DOMAINS:$BOT2_SKILLS:$BOT2_SCOPES"
        "$BOT3_ID:$BOT3_PROFILE:$BOT3_SUMMARY:$BOT3_DOMAINS:$BOT3_SKILLS:$BOT3_SCOPES"
        "$BOT4_ID:$BOT4_PROFILE:$BOT4_SUMMARY:$BOT4_DOMAINS:$BOT4_SKILLS:$BOT4_SCOPES"
        "$BOT5_ID:$BOT5_PROFILE:$BOT5_SUMMARY:$BOT5_DOMAINS:$BOT5_SKILLS:$BOT5_SCOPES"
    )
    for bc in "${bot_configs[@]}"; do
        IFS=':' read -r id profile summary domains skills scopes <<< "$bc"
        local _log=$(mktemp)
        onboard_logs+=("$_log")
        onboard_bot_quiet "$id" "$profile" "$summary" "$domains" "$skills" "$scopes" "$_log" &
        onboard_pids+=($!)
    done

    # Print a single-line progress indicator while onboarding runs.
    info "Onboarding 5 bots in parallel..."
    local finished=0
    for pid in "${onboard_pids[@]}"; do
        wait "$pid" && finished=$((finished + 1)) || true
    done

    local failed=$(( ${#onboard_pids[@]} - finished ))

    # Replay each bot's buffered output sequentially (clean, no interleaving).
    for log in "${onboard_logs[@]}"; do
        cat "$log"
        rm -f "$log"
    done

    if [ "$failed" -gt 0 ]; then
        fail "$failed bot(s) failed to onboard"
        return 1
    fi

    pass "All bots onboarded!"
}
