#!/usr/bin/env bash
# Manifest validation, runtime selection and the shared rule host. Sourced by bots.sh.

BOTS_DYNAMIC_REQUIRED_PROFILE_FILES=(
    "AGENTS.md"
    "IDENTITY.md"
    "KNOWLEDGE.md"
)

BOTS_DYNAMIC_OPTIONAL_PROFILE_FILES=(
    "SOUL.md"
    "USER.md"
    "TOOLS.md"
    "HEARTBEAT.md"
    "MEMORY.md"
    "BOOTSTRAP.md"
    "OKR.md"
    "OUTPUT.md"
    "RULES.md"
    "SAFETY.md"
)

bots_dynamic_enabled() {
    [ -n "${BOTS_PROFILE_DIR:-}" ]
}

bots_dynamic_profile_dir() {
    local dir="${BOTS_PROFILE_DIR:-}"
    [ -n "$dir" ] || return 1
    case "$dir" in
        /*) ;;
        *) dir="$PROJECT_ROOT/$dir" ;;
    esac
    # Canonicalize equivalent spellings (trailing slashes, .., symlinks) so
    # manifest paths, PID keys, and live rule-host matching always agree.
    if [ -d "$dir" ]; then
        (CDPATH= cd -P -- "$dir" && pwd -P)
    else
        printf '%s\n' "$dir"
    fi
}

bots_dynamic_manifest() {
    local dir
    dir="$(bots_dynamic_profile_dir)" || return 1
    printf '%s/bots.json\n' "$dir"
}

bots_dynamic_raw_profile_dir() {
    local dir="${BOTS_PROFILE_DIR:-}"
    [ -n "$dir" ] || return 1
    case "$dir" in
        /*) printf '%s\n' "$dir" ;;
        *) printf '%s/%s\n' "$PROJECT_ROOT" "$dir" ;;
    esac
}

bots_dynamic_group_key_for_dir() {
    local dir="$1" base safe_base hash
    base="$(basename "$dir")"
    safe_base="$(printf '%s' "$base" | tr -c 'A-Za-z0-9_-' '-')"
    if command -v shasum >/dev/null 2>&1; then
        hash="$(printf '%s' "$dir" | LC_ALL=C LANG=C shasum -a 256 | awk '{print substr($1,1,12)}')"
    else
        hash="$(printf '%s' "$dir" | cksum | awk '{print $1}')"
    fi
    printf '%s-%s\n' "${safe_base:-bots}" "$hash"
}

bots_dynamic_group_key() {
    local dir
    dir="$(bots_dynamic_profile_dir)" || return 1
    bots_dynamic_group_key_for_dir "$dir"
}

bots_dynamic_manifest_version() {
    jq -r '.version // empty' "$(bots_dynamic_manifest)"
}

bots_dynamic_fusion_enabled() {
    local manifest
    manifest="$(bots_dynamic_manifest)"
    if [ ! -f "$manifest" ]; then
        return 1
    fi
    # Profile-level opt-in: bcsfuse.fusion_enable must be exactly true.
    if jq -e '.bcsfuse.fusion_enable == true' "$manifest" >/dev/null 2>&1; then
        return 0
    fi
    # Env override to preserve legacy auto-enable behavior for CI/demos.
    if [ "${BCSFUSE_FORCE_ENABLE_FUSION:-0}" = "1" ]; then
        return 0
    fi
    return 1
}

bots_dynamic_has_runtime() {
    local runtime="$1"
    jq -e --arg runtime "$runtime" --arg excluded_source "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" \
        'any(.bots[]; ($excluded_source == "" or (.source // "") != $excluded_source) and ((.runtime.type // "openclaw") == $runtime))' \
        "$(bots_dynamic_manifest)" >/dev/null 2>&1
}

bots_dynamic_log_file() {
    printf '%s/bots_%s.log\n' "$LOG_DIR" "$(bots_dynamic_group_key)"
}

bots_dynamic_rule_pid_file() {
    printf '%s/bots_%s_rule.pid\n' "$DEP_DIR" "$(bots_dynamic_group_key)"
}

bots_dynamic_rule_status_file() {
    printf '%s/bots_%s_rule.status.json\n' "$LOG_DIR" "$(bots_dynamic_group_key)"
}

bots_dynamic_rule_log_file() {
    printf '%s/bots_%s_rule.log\n' "$LOG_DIR" "$(bots_dynamic_group_key)"
}

bots_dynamic_rule_binary() {
    if [ -n "${BCS_RULE_BOT_BIN:-}" ]; then
        printf '%s\n' "$BCS_RULE_BOT_BIN"
        return
    fi

    local target_dir="${CARGO_TARGET_DIR:-${BCS_DIR}/target}"
    case "$target_dir" in
        /*) printf '%s/debug/bcs-rule-bot\n' "$target_dir" ;;
        *) printf '%s/%s/debug/bcs-rule-bot\n' "$BCS_DIR" "$target_dir" ;;
    esac
}

_bots_dynamic_canonical_path() {
    local target="$1" pid="${2:-}" proc_cwd="" dir base canon_dir
    [ -n "$target" ] || return 1
    case "$target" in
        /*) ;;
        *)
            if [ -n "$pid" ]; then
                proc_cwd="$(process_cwd "$pid" 2>/dev/null || true)"
            fi
            if [ -n "$proc_cwd" ]; then
                target="${proc_cwd%/}/${target}"
            fi
            ;;
    esac
    if [ -d "$target" ]; then
        (CDPATH= cd -P -- "$target" 2>/dev/null && pwd -P)
        return $?
    fi
    while [ "$target" != / ] && [ "${target%/}" != "$target" ]; do
        target="${target%/}"
    done
    dir="${target%/*}"
    base="${target##*/}"
    [ -n "$dir" ] || dir="/"
    if [ -d "$dir" ]; then
        canon_dir="$(CDPATH= cd -P -- "$dir" 2>/dev/null && pwd -P)" || return 1
        if [ "$canon_dir" = / ]; then
            printf '/%s\n' "$base"
        else
            printf '%s/%s\n' "$canon_dir" "$base"
        fi
        return 0
    fi
    printf '%s\n' "$target"
}

_bots_dynamic_exec_matches_binary() {
    local exec_token="$1" binary="$2" pid="${3:-}" mode="${4:-exact}" canon_exec canon_bin
    [ -n "$exec_token" ] && [ -n "$binary" ] || return 1
    if [ "$exec_token" = "$binary" ]; then
        return 0
    fi
    canon_exec="$(_bots_dynamic_canonical_path "$exec_token" "$pid" 2>/dev/null || true)"
    canon_bin="$(_bots_dynamic_canonical_path "$binary" "" 2>/dev/null || true)"
    if [ -n "$canon_exec" ] && [ -n "$canon_bin" ] && [ "$canon_exec" = "$canon_bin" ]; then
        return 0
    fi
    if [ "$mode" = "any_rule" ]; then
        # In any_rule mode, allow custom binary names (e.g. switched
        # CARGO_TARGET_DIR or custom BCS_RULE_BOT_BIN) as long as the parsed
        # command carries explicit rule-host flags (`run` + `--manifest` +
        # `--profile-root`), so unrelated reused PIDs are still ignored.
        [ -n "$exec_token" ]
        return $?
    fi
    return 1
}

_bots_dynamic_extract_rule_args_from_ps() {
    local command="$1" binary="$2" pid="${3:-}" mode="${4:-exact}" prefix rest interp after_interp env_next
    prefix="${command%% run *}"
    [ "$prefix" != "$command" ] || return 1
    rest="${command#* run }"
    prefix="${prefix#"${prefix%%[![:space:]]*}"}"

    if ! _bots_dynamic_exec_matches_binary "$prefix" "$binary" "$pid" "$mode"; then
        interp="${prefix%%[[:space:]]*}"
        after_interp="${prefix#"$interp"}"
        after_interp="${after_interp#"${after_interp%%[![:space:]]*}"}"
        case "$interp" in
            bash|*/bash|sh|*/sh)
                _bots_dynamic_exec_matches_binary "$after_interp" "$binary" "$pid" "$mode" || return 1
                ;;
            env|*/env)
                env_next="${after_interp%%[[:space:]]*}"
                after_interp="${after_interp#"$env_next"}"
                after_interp="${after_interp#"${after_interp%%[![:space:]]*}"}"
                case "$env_next" in
                    bash|sh)
                        _bots_dynamic_exec_matches_binary "$after_interp" "$binary" "$pid" "$mode" || return 1
                        ;;
                    *) return 1 ;;
                esac
                ;;
            *) return 1 ;;
        esac
    fi

    awk -v rest="$rest" -v mode="$mode" '
        function extract_flag(s, target,    i, best_pos, sep, next_pos, p, f, flen, val, flags) {
            flags[1] = "--manifest"
            flags[2] = "--bcs-url"
            flags[3] = "--profile-root"
            flags[4] = "--profile-prefix"
            flags[5] = "--status-file"
            s = " " s
            best_pos = 0
            for (i = 1; i <= length(s); i++) {
                if (substr(s, i, 1) ~ /[ \t]/ && substr(s, i + 1, length(target)) == target) {
                    sep = substr(s, i + 1 + length(target), 1)
                    if (sep == " " || sep == "\t" || sep == "=") {
                        best_pos = i + 1 + length(target) + 1
                        break
                    }
                }
            }
            if (best_pos == 0) return ""
            if (sep != "=") {
                while (best_pos <= length(s) && substr(s, best_pos, 1) ~ /[ \t]/) {
                    best_pos++
                }
            }
            next_pos = length(s) + 1
            for (p = best_pos; p <= length(s); p++) {
                if (substr(s, p, 1) ~ /[ \t]/) {
                    for (f = 1; f <= 5; f++) {
                        flen = length(flags[f])
                        if (substr(s, p + 1, flen) == flags[f]) {
                            sep = substr(s, p + 1 + flen, 1)
                            if (sep == "" || sep == " " || sep == "\t" || sep == "=") {
                                next_pos = p
                                break
                            }
                        }
                    }
                    if (next_pos != length(s) + 1) break
                }
            }
            val = substr(s, best_pos, next_pos - best_pos)
            sub(/[ \t]+$/, "", val)
            return val
        }
        BEGIN {
            m = extract_flag(rest, "--manifest")
            u = extract_flag(rest, "--bcs-url")
            p = extract_flag(rest, "--profile-root")
            if (mode == "any_rule" && (m == "" || p == "")) exit 1
            printf "%s\037%s\037%s\n", m, u, p
        }
    '
}

_bots_dynamic_read_rule_args() {
    local pid="$1" binary="$2" mode="${3:-exact}"
    if [ "${BOTS_RULE_FORCE_PS_PARSE:-0}" != "1" ] && [ -r "/proc/${pid}/cmdline" ]; then
        local argv=() arg="" argc idx=0
        local cmd_manifest="" cmd_bcs_url="" cmd_profile_root=""
        while IFS= read -r -d '' arg; do
            argv+=("$arg")
        done < "/proc/${pid}/cmdline"
        [ -n "$arg" ] && argv+=("$arg")
        argc="${#argv[@]}"
        if [ "$argc" -ge 2 ] && _bots_dynamic_exec_matches_binary "${argv[0]}" "$binary" "$pid" "$mode" && [ "${argv[1]}" = "run" ]; then
            idx=2
        elif [ "$argc" -ge 3 ]; then
            case "${argv[0]}" in
                bash|*/bash|sh|*/sh)
                    if _bots_dynamic_exec_matches_binary "${argv[1]}" "$binary" "$pid" "$mode" && [ "${argv[2]}" = "run" ]; then
                        idx=3
                    fi
                    ;;
                env|*/env)
                    if [ "$argc" -ge 4 ]; then
                        case "${argv[1]}" in
                            bash|sh)
                                if _bots_dynamic_exec_matches_binary "${argv[2]}" "$binary" "$pid" "$mode" && [ "${argv[3]}" = "run" ]; then
                                    idx=4
                                fi
                                ;;
                        esac
                    fi
                    ;;
            esac
        fi
        [ "$idx" -gt 0 ] || return 1
        while [ "$idx" -lt "$argc" ]; do
            case "${argv[$idx]}" in
                --manifest)
                    idx=$((idx + 1))
                    [ "$idx" -lt "$argc" ] || return 1
                    cmd_manifest="${argv[$idx]}"
                    ;;
                --manifest=*)
                    cmd_manifest="${argv[$idx]#--manifest=}"
                    ;;
                --bcs-url)
                    idx=$((idx + 1))
                    [ "$idx" -lt "$argc" ] || return 1
                    cmd_bcs_url="${argv[$idx]}"
                    ;;
                --bcs-url=*)
                    cmd_bcs_url="${argv[$idx]#--bcs-url=}"
                    ;;
                --profile-root)
                    idx=$((idx + 1))
                    [ "$idx" -lt "$argc" ] || return 1
                    cmd_profile_root="${argv[$idx]}"
                    ;;
                --profile-root=*)
                    cmd_profile_root="${argv[$idx]#--profile-root=}"
                    ;;
            esac
            idx=$((idx + 1))
        done
        if [ "$mode" = "any_rule" ] && { [ -z "$cmd_manifest" ] || [ -z "$cmd_profile_root" ]; }; then
            return 1
        fi
        printf '%s\037%s\037%s\n' "$cmd_manifest" "$cmd_bcs_url" "$cmd_profile_root"
        return 0
    fi

    local command
    command="$(ps -ww -p "$pid" -o command= 2>/dev/null || true)"
    [ -n "$command" ] || return 1
    _bots_dynamic_extract_rule_args_from_ps "$command" "$binary" "$pid" "$mode"
}

# Rule host PID file inspection:
#   rc=0: live rule host matching this instance (binary, --manifest, --bcs-url, --profile-root)
#   rc=1: PID file absent or PID is confirmed dead (stale)
#   rc=2: PID file corrupt/non-regular, unrelated reused PID, or live rule host with an independent --profile-root
#   rc=3: live rule host sharing this --profile-root (different binary/CARGO_TARGET_DIR, manifest, BCS URL, or EPERM)
bots_dynamic_rule_pid_state() {
    local pid_file="$1"
    local expected_manifest="$2"
    local pid binary expected_bcs_url expected_profile_root can_signal=true
    local parsed="" parse_rc=0 exact_binary=true
    local cmd_manifest="" cmd_bcs_url="" cmd_profile_root=""
    local canon_manifest="" canon_profile_root=""

    [ -e "$pid_file" ] || [ -L "$pid_file" ] || return 1
    if [ ! -f "$pid_file" ] || [ -L "$pid_file" ]; then
        return 2
    fi
    pid="$(cat "$pid_file" 2>/dev/null || true)"
    case "$pid" in
        ''|*[!0-9]*) return 2 ;;
    esac
    if ! kill -0 "$pid" 2>/dev/null; then
        # EPERM also fails kill -0. Only a missing process is stale.
        local ps_rc=0
        ps -p "$pid" >/dev/null 2>&1 || ps_rc=$?
        case "$ps_rc" in
            0) can_signal=false ;;
            1) return 1 ;;
            *) return 2 ;;
        esac
    fi

    binary="$(bots_dynamic_rule_binary)"
    expected_bcs_url="ws://127.0.0.1:${BCS_PORT}/ws/bot"
    expected_profile_root="$(_bots_dynamic_canonical_path "${OPENCLAW_PROFILE_ROOT:-$HOME}" "")" || return 2

    parsed="$(_bots_dynamic_read_rule_args "$pid" "$binary" exact)" || parse_rc=$?
    if [ "$parse_rc" -ne 0 ]; then
        exact_binary=false
        parse_rc=0
        parsed="$(_bots_dynamic_read_rule_args "$pid" "$binary" any_rule)" || parse_rc=$?
        if [ "$parse_rc" -ne 0 ]; then
            return 2
        fi
    fi
    IFS=$'\x1f' read -r cmd_manifest cmd_bcs_url cmd_profile_root <<< "$parsed"

    [ -n "$cmd_profile_root" ] || return 3
    canon_profile_root="$(_bots_dynamic_canonical_path "$cmd_profile_root" "$pid")" || return 3
    # An active rule host targeting a distinct profile root cannot touch our
    # profiles; treat it as an independent instance (rc=2) rather than a conflict.
    [ "$canon_profile_root" = "$expected_profile_root" ] || return 2

    # Same profile root: when no expected_manifest is provided (e.g. default
    # 5-bot reset), any active rule host sharing this profile root conflicts.
    # Otherwise, any mismatch in binary path, manifest, BCS URL, or signal
    # permission must block destructive reset (rc=3) instead of being skipped.
    [ -n "$expected_manifest" ] || return 3
    [ "$exact_binary" = true ] || return 3
    [ -n "$cmd_manifest" ] && [ -n "$cmd_bcs_url" ] || return 3
    canon_manifest="$(_bots_dynamic_canonical_path "$cmd_manifest" "$pid")" || return 3
    [ "$canon_manifest" = "$expected_manifest" ] || return 3
    [ "$cmd_bcs_url" = "$expected_bcs_url" ] && [ "$can_signal" = true ] || return 3

    return 0
}

bots_dynamic_check_rule_profile_ownership() {
    local manifest="" candidate state
    if bots_dynamic_enabled; then
        manifest="$(bots_dynamic_manifest)" || return 1
    fi
    # Check every historical spelling, even if we also have a current host.
    for candidate in "${DEP_DIR}"/bots_*_rule.pid; do
        [ -f "$candidate" ] || continue
        state=0
        bots_dynamic_rule_pid_state "$candidate" "$manifest" || state=$?
        if [ "$state" -eq 3 ]; then
            log_error "Refusing to reset profiles in use by rule host ${candidate}. Stop it first as its owner with the matching --bcs-port."
            return 1
        fi
    done
    return 0
}

bots_dynamic_rule_pid_matches_file() {
    local rc=0
    bots_dynamic_rule_pid_state "$1" "$2" || rc=$?
    [ "$rc" -eq 0 ]
}

bots_dynamic_active_rule_pid_file() {
    local canon_pid raw_dir canon_dir raw_pid="" manifest candidate
    manifest="$(bots_dynamic_manifest)" || return 1
    canon_pid="$(bots_dynamic_rule_pid_file)"
    if bots_dynamic_rule_pid_matches_file "$canon_pid" "$manifest"; then
        printf '%s\n' "$canon_pid"
        return 0
    fi
    # Backward compatibility: check PID file computed from uncanonicalized path spelling.
    canon_dir="$(bots_dynamic_profile_dir)" || return 1
    raw_dir="$(bots_dynamic_raw_profile_dir 2>/dev/null || true)"
    if [ -n "$raw_dir" ] && [ "$raw_dir" != "$canon_dir" ]; then
        raw_pid="${DEP_DIR}/bots_$(bots_dynamic_group_key_for_dir "$raw_dir")_rule.pid"
        if bots_dynamic_rule_pid_matches_file "$raw_pid" "$manifest"; then
            printf '%s\n' "$raw_pid"
            return 0
        fi
    fi
    # Fallback: scan historical rule PID files in DEP_DIR in case the host was
    # started with a different path spelling (e.g. DIR/, DIR, or ./DIR) before upgrade.
    for candidate in "${DEP_DIR}"/bots_*_rule.pid; do
        [ -f "$candidate" ] || continue
        [ "$candidate" = "$canon_pid" ] && continue
        [ -n "$raw_pid" ] && [ "$candidate" = "$raw_pid" ] && continue
        if bots_dynamic_rule_pid_matches_file "$candidate" "$manifest"; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

bots_dynamic_rule_process_matches() {
    bots_dynamic_active_rule_pid_file >/dev/null 2>&1
}

bots_dynamic_rule_profile_ready() {
    local profile="$1"
    local status_file updated_at now_ms max_age_ms
    bots_dynamic_rule_process_matches || return 1
    status_file="$(bots_dynamic_rule_status_file)"
    [ -f "$status_file" ] || return 1
    jq -e --arg profile "$profile" \
        '.bots[$profile].state == "connected"' \
        "$status_file" >/dev/null 2>&1 || return 1
    updated_at="$(jq -r '.updated_at // 0' "$status_file" 2>/dev/null)"
    case "$updated_at" in
        ''|*[!0-9]*) return 1 ;;
    esac
    now_ms=$(( $(date +%s) * 1000 ))
    max_age_ms="${BCS_RULE_BOT_STATUS_MAX_AGE_MS:-90000}"
    case "$max_age_ms" in
        ''|*[!0-9]*) max_age_ms=90000 ;;
    esac
    [ "$updated_at" -le "$now_ms" ] && [ $((now_ms - updated_at)) -le "$max_age_ms" ]
}

bots_dynamic_rule_profile_behavior() {
    local profile="$1"
    jq -r --arg profile "$profile" \
        '.bots[$profile].behavior // "unknown"' \
        "$(bots_dynamic_rule_status_file)" 2>/dev/null
}

bots_dynamic_build_rule_bot() {
    local binary
    binary="$(bots_dynamic_rule_binary)"
    if [ -n "${BCS_RULE_BOT_BIN:-}" ] && [ -x "$binary" ]; then
        return 0
    fi
    if ! check_command cargo; then
        if [ -x "$binary" ]; then
            return 0
        fi
        log_error "cargo not found; it is required to build bcs-rule-bot"
        return 1
    fi

    log_info "Building bcs-rule-bot..."
    if ! (cd "$BCS_DIR" && cargo build -p bcs-rule-bot) >> "$(bots_dynamic_log_file)" 2>&1; then
        log_error "Failed to build bcs-rule-bot; check $(bots_dynamic_log_file)"
        return 1
    fi
    if [ ! -x "$binary" ]; then
        log_error "bcs-rule-bot binary not found after build: ${binary}"
        return 1
    fi
}

bots_dynamic_validate_v2_manifest() {
    bots_dynamic_build_rule_bot || return 1
    if ! "$(bots_dynamic_rule_binary)" validate \
        --manifest "$(bots_dynamic_manifest)" >> "$(bots_dynamic_log_file)" 2>&1; then
        log_error "Invalid version 2 bot manifest; check $(bots_dynamic_log_file)"
        return 1
    fi
}

bots_dynamic_start_rule_host() {
    local pid_file status_file log_file binary profile_root profile_prefix pid waited=0
    if bots_dynamic_rule_process_matches; then
        log_error "Rule bot host is already running for --profile-dir ${BOTS_PROFILE_DIR}"
        return 1
    fi

    pid_file="$(bots_dynamic_rule_pid_file)"
    status_file="$(bots_dynamic_rule_status_file)"
    log_file="$(bots_dynamic_rule_log_file)"
    binary="$(bots_dynamic_rule_binary)"
    profile_root="${OPENCLAW_PROFILE_ROOT:-$HOME}"
    profile_prefix="${OPENCLAW_PROFILE_PREFIX-.openclaw-}"
    rm -f "$pid_file" "$status_file"

    log_info "Starting rule bot host for --profile-dir ${BOTS_PROFILE_DIR}..."
    RUST_LOG="${RUST_LOG:-bcs_rule_bot=info}" \
    nohup "$binary" run \
        --manifest "$(bots_dynamic_manifest)" \
        --bcs-url "ws://127.0.0.1:${BCS_PORT}/ws/bot" \
        --profile-root "$profile_root" \
        --profile-prefix "$profile_prefix" \
        --status-file "$status_file" > "$log_file" 2>&1 < /dev/null &
    pid="$!"
    printf '%s\n' "$pid" > "$pid_file"

    while [ "$waited" -lt 5 ]; do
        if ! kill -0 "$pid" 2>/dev/null; then
            log_error "Rule bot host exited during startup; check ${log_file}"
            rm -f "$pid_file"
            return 1
        fi
        if [ -f "$status_file" ]; then
            log_info "Rule bot host started (PID: ${pid})"
            return 0
        fi
        sleep 1
        waited=$((waited + 1))
    done

    log_info "Rule bot host started (PID: ${pid}); waiting for BCS connections"
}

bots_dynamic_stop_rule_host() {
    local pid_file raw_dir canon_dir raw_pid="" active_pid_file="" pid waited=0 manifest state=0
    pid_file="$(bots_dynamic_rule_pid_file)"
    manifest="$(bots_dynamic_manifest)" || return 1

    # 1. Inspect canonical PID file first; never treat a live foreign or
    # unverifiable PID as stale.
    bots_dynamic_rule_pid_state "$pid_file" "$manifest" || state=$?
    if [ "$state" -eq 0 ]; then
        active_pid_file="$pid_file"
    elif [ "$state" -gt 1 ]; then
        pid="$(cat "$pid_file" 2>/dev/null || true)"
        log_error "Refusing to stop or remove rule bot PID file ${pid_file}: PID ${pid:-invalid} is alive or unverifiable and does not match this instance"
        return 1
    fi

    # 2. Backward compatibility: check PID file from uncanonicalized spelling.
    if [ -z "$active_pid_file" ]; then
        canon_dir="$(bots_dynamic_profile_dir)" || return 1
        raw_dir="$(bots_dynamic_raw_profile_dir 2>/dev/null || true)"
        if [ -n "$raw_dir" ] && [ "$raw_dir" != "$canon_dir" ]; then
            raw_pid="${DEP_DIR}/bots_$(bots_dynamic_group_key_for_dir "$raw_dir")_rule.pid"
            state=0
            bots_dynamic_rule_pid_state "$raw_pid" "$manifest" || state=$?
            if [ "$state" -eq 0 ]; then
                active_pid_file="$raw_pid"
            elif [ "$state" -gt 1 ]; then
                pid="$(cat "$raw_pid" 2>/dev/null || true)"
                log_error "Refusing to stop or remove rule bot PID file ${raw_pid}: PID ${pid:-invalid} is alive or unverifiable and does not match this instance"
                return 1
            fi
        fi
    fi

    # 3. Fallback scan for historical spellings in DEP_DIR (matches only when
    # binary, --manifest, --bcs-url, and --profile-root all match this instance).
    if [ -z "$active_pid_file" ]; then
        local candidate
        for candidate in "${DEP_DIR}"/bots_*_rule.pid; do
            [ -f "$candidate" ] || continue
            [ "$candidate" = "$pid_file" ] && continue
            [ -n "$raw_pid" ] && [ "$candidate" = "$raw_pid" ] && continue
            state=0
            bots_dynamic_rule_pid_state "$candidate" "$manifest" || state=$?
            if [ "$state" -eq 0 ]; then
                active_pid_file="$candidate"
                break
            fi
        done
    fi

    if [ -z "$active_pid_file" ]; then
        if [ -f "$pid_file" ]; then
            log_warn "Removing stale rule bot PID file: ${pid_file}"
            rm -f "$pid_file" || return 1
        fi
        if [ -n "$raw_pid" ] && [ -f "$raw_pid" ]; then
            log_warn "Removing stale rule bot PID file: ${raw_pid}"
            rm -f "$raw_pid" || return 1
        fi
        rm -f "$(bots_dynamic_rule_status_file)" || return 1
        return 0
    fi

    pid="$(cat "$active_pid_file")"
    log_info "Stopping rule bot host (PID: ${pid})..."
    kill "$pid" 2>/dev/null || true
    while [ "$waited" -lt 10 ] && kill -0 "$pid" 2>/dev/null; do
        sleep 1
        waited=$((waited + 1))
    done
    if kill -0 "$pid" 2>/dev/null && bots_dynamic_rule_pid_matches_file "$active_pid_file" "$manifest"; then
        log_warn "Rule bot host did not stop gracefully; terminating PID ${pid}"
        kill -9 "$pid" 2>/dev/null || true
        sleep 1
    fi
    if kill -0 "$pid" 2>/dev/null && bots_dynamic_rule_pid_matches_file "$active_pid_file" "$manifest"; then
        log_error "Failed to stop rule bot host (PID: ${pid}); preserving PID file"
        return 1
    fi
    rm -f "$active_pid_file" "$pid_file" "$(bots_dynamic_rule_status_file)" || return 1
}

bots_dynamic_workspace_root() {
    printf '%s\n' "${OPENCLAW_WORKSPACE_ROOT:-${BCS_DIR}/bcs_bots_test_dir}"
}

bots_dynamic_workspace_dir() {
    local name="$1"
    local profile="$2"
    local source="${3:-$profile}"
    local root
    root="$(bots_dynamic_workspace_root)"
    case "${OPENCLAW_WORKSPACE_LAYOUT:-profile-source}" in
        profile)
            printf '%s/%s\n' "$root" "$profile"
            ;;
        profile-source)
            printf '%s/%s/workspace\n' "$root" "$source"
            ;;
        *)
            printf '%s/%s/workspace\n' "$root" "$name"
            ;;
    esac
}

bots_dynamic_specs() {
    local manifest
    manifest="$(bots_dynamic_manifest)"
    jq -r --arg excluded_source "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" '
      . as $root
      | ($root.port_start // 0 | tonumber) as $start
      | ($root.port_step // 1 | tonumber) as $step
      | ($root.scopes // "local") as $default_scopes
      | $root.bots
      | to_entries[]
      | .key as $idx
      | .value as $bot
      | select($excluded_source == "" or ($bot.source // "") != $excluded_source)
      | ($bot.runtime.type // "openclaw") as $runtime
      | [
          $bot.name,
          $bot.profile,
          (if $runtime == "openclaw" then ($start + ($idx * $step) | tostring) else "-" end),
          ($bot.source // "-"),
          $bot.summary,
          $bot.domains,
          $bot.skills,
          # Bash read collapses adjacent tab separators. Keep empty CSVs in column 8.
          ($bot.scopes // $default_scopes | if . == "" then " " else . end),
          $runtime
        ]
      | @tsv
    ' "$manifest"
}

bots_dynamic_profile_lifecycle() {
    local profile="$1"
    local manifest
    manifest="$(bots_dynamic_manifest 2>/dev/null || true)"
    if [ -z "$manifest" ] || [ ! -f "$manifest" ]; then
        printf 'resident\n'
        return 0
    fi
    jq -r --arg profile "$profile" '(.bots[] | select(.profile == $profile) | .lifecycle) // "resident"' "$manifest" 2>/dev/null | head -1 | awk 'NF {print; found=1} END {if (!found) print "resident"}'
}

bots_dynamic_count() {
    jq -r --arg excluded_source "${BOTS_EXCLUDED_PROFILE_SOURCE:-}" \
        '[.bots[] | select($excluded_source == "" or (.source // "") != $excluded_source)] | length' \
        "$(bots_dynamic_manifest)"
}

bots_dynamic_validate_manifest() {
    if ! check_command jq; then
        log_error "jq not found. Install jq before using --profile-dir."
        return 1
    fi

    local dir manifest
    dir="$(bots_dynamic_profile_dir)"
    manifest="$(bots_dynamic_manifest)"

    if [ ! -d "$dir" ]; then
        log_error "Bot profile directory not found: ${dir}"
        return 1
    fi
    if [ ! -f "$manifest" ]; then
        log_error "Bot manifest not found: ${manifest}"
        return 1
    fi
    if ! jq empty "$manifest" >/dev/null 2>&1; then
        log_error "Bot manifest is not valid JSON: ${manifest}"
        return 1
    fi
    if ! jq -e '
        def keys_allowed($allowed):
            ((keys - $allowed) | length) == 0;
        def common_bot:
            (.profile | type == "string" and test("^[A-Za-z0-9_-]+$"))
            and (.name | type == "string" and length > 0)
            and (.summary | type == "string" and length > 0)
            and (.domains | type == "string" and length > 0)
            and (.skills | type == "string" and length > 0)
            and ((has("lifecycle") | not) or .lifecycle == "resident" or .lifecycle == "ephemeral");
        def ports:
            (.port_start | type == "number")
            and (.port_step | type == "number")
            and (.port_step > 0);
        (.bots | type == "array")
        and (.bots | length > 0)
        and (
            (
                .version == 1
                and ports
                and all(.bots[];
                    common_bot
                    and (.source | type == "string" and length > 0)
                )
            )
            or
            (
                .version == 2
                and keys_allowed(["version", "name", "port_start", "port_step", "scopes", "bots", "bcsfuse"])
                and (.name | type == "string" and length > 0)
                and all(.bots[];
                    common_bot
                    and keys_allowed(["source", "profile", "name", "summary", "domains", "skills", "scopes", "runtime", "lifecycle"])
                    and ((.runtime.type // "openclaw") as $runtime
                        | ($runtime == "openclaw" or $runtime == "rule")
                        and (
                            if has("runtime")
                            then (.runtime | type == "object")
                                and (.runtime | keys_allowed(
                                    if $runtime == "rule"
                                    then ["type", "response_delay_ms", "behavior"]
                                    else ["type"]
                                    end
                                ))
                            else true
                            end
                        )
                        and if $runtime == "rule"
                            then ((has("source") | not) and (.runtime.behavior | type == "object"))
                            else (.source | type == "string" and length > 0)
                            end)
                )
                and (
                    if any(.bots[]; (.runtime.type // "openclaw") == "openclaw")
                    then ports
                    else true
                    end
                )
            )
        )
      ' "$manifest" >/dev/null; then
        log_error "Invalid bot manifest schema: ${manifest}"
        log_error "Supported versions: 1 (OpenClaw only) and 2 (OpenClaw/rule runtimes)."
        log_error "Required per-bot fields: profile, name, summary, domains, skills."
        log_error "Runtime profile must match: [A-Za-z0-9_-]"
        return 1
    fi

    local seen_profiles="" seen_ports="" has_error=false
    local name profile port source summary domains skills scopes runtime source_dir file
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime; do
        if [ "$runtime" = "openclaw" ]; then
            case "$source" in
                ""|"-"|*/*|*..*)
                    log_error "${name}: source must be a direct child directory name, got: ${source}"
                    has_error=true
                    ;;
            esac
            source_dir="${dir}/${source}"
            if [ ! -d "$source_dir" ]; then
                log_error "${name}: source directory not found: ${source_dir}"
                has_error=true
            else
                for file in "${BOTS_DYNAMIC_REQUIRED_PROFILE_FILES[@]}"; do
                    if [ ! -f "${source_dir}/${file}" ]; then
                        log_error "${name}: required profile file missing: ${source_dir}/${file}"
                        has_error=true
                    fi
                done
            fi

            case "$port" in
                ''|*[!0-9]*)
                    log_error "${name}: computed port is not numeric: ${port}"
                    has_error=true
                    ;;
                *)
                    if [ "$port" -lt 1 ] || [ "$port" -gt 65535 ]; then
                        log_error "${name}: computed port out of range: ${port}"
                        has_error=true
                    fi
                    ;;
            esac
        fi

        case " ${seen_profiles} " in
            *" ${profile} "*)
                log_error "Duplicate bot runtime profile in manifest: ${profile}"
                has_error=true
                ;;
        esac
        if [ "$runtime" = "openclaw" ]; then
            case " ${seen_ports} " in
                *" ${port} "*)
                    log_error "Duplicate computed bot port in manifest: ${port}"
                    has_error=true
                    ;;
            esac
            seen_ports="${seen_ports} ${port}"
        fi
        seen_profiles="${seen_profiles} ${profile}"
    done < <(bots_dynamic_specs)

    [ "$has_error" = false ]
}
