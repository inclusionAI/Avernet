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

bots_dynamic_rule_pid_matches_file() {
    local pid_file="$1"
    local expected_manifest="$2"
    local pid command binary cmd_manifest cmd_dir canon_dir
    [ -f "$pid_file" ] || return 1
    pid="$(cat "$pid_file" 2>/dev/null || true)"
    case "$pid" in
        ''|*[!0-9]*) return 1 ;;
    esac
    kill -0 "$pid" 2>/dev/null || return 1

    command="$(ps -p "$pid" -o command= 2>/dev/null || true)"
    binary="$(bots_dynamic_rule_binary)"
    case "$command" in
        *"${binary}"*" run "*"--manifest ${expected_manifest}"*) return 0 ;;
        *"${binary}"*" run "*"--manifest "*)
            cmd_manifest="$(printf '%s\n' "$command" | sed -n 's/.*--manifest \([^[:space:]]*\).*/\1/p')"
            if [ -n "$cmd_manifest" ] && [ ! -f "$cmd_manifest" ]; then
                case "$cmd_manifest" in
                    /*) ;;
                    *)
                        local proc_cwd
                        proc_cwd="$(process_cwd "$pid" 2>/dev/null || true)"
                        if [ -n "$proc_cwd" ] && [ -f "${proc_cwd}/${cmd_manifest}" ]; then
                            cmd_manifest="${proc_cwd}/${cmd_manifest}"
                        fi
                        ;;
                esac
            fi
            if [ -n "$cmd_manifest" ] && [ -f "$cmd_manifest" ]; then
                cmd_dir="$(dirname "$cmd_manifest")"
                canon_dir="$(CDPATH= cd -P -- "$cmd_dir" 2>/dev/null && pwd -P)" || return 1
                [ "${canon_dir}/$(basename "$cmd_manifest")" = "$expected_manifest" ] && return 0
            fi
            return 1
            ;;
        *) return 1 ;;
    esac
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
    local pid_file active_pid_file pid waited=0 manifest
    pid_file="$(bots_dynamic_rule_pid_file)"
    manifest="$(bots_dynamic_manifest)" || return 1
    if ! active_pid_file="$(bots_dynamic_active_rule_pid_file)"; then
        if [ -f "$pid_file" ]; then
            log_warn "Removing stale rule bot PID file: ${pid_file}"
        fi
        rm -f "$pid_file" "$(bots_dynamic_rule_status_file)"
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
