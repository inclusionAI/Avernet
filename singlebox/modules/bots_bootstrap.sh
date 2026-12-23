#!/usr/bin/env bash
# A failed first start can leave registered residents alongside unstarted ones.
# Bind a one-use retry to this group and its observed identities, not its logs.
[[ -n "${_BOTS_BOOTSTRAP_SH_LOADED:-}" ]] && return 0
_BOTS_BOOTSTRAP_SH_LOADED=1
BOTS_DYNAMIC_STARTED_PIDS=()

bots_bootstrap_file() {
    local group
    group="$(bots_dynamic_group_key)" || return 1
    printf '%s/.singlebox-bootstrap-%s.json\n' "${OPENCLAW_PROFILE_ROOT:-$HOME}" "$group"
}

bots_bootstrap_state() {
    local dir specs state name profile port source summary domains skills scopes runtime lifecycle session_file uuid
    dir="$(bots_dynamic_profile_dir)" || return 1
    specs="$(bots_dynamic_specs)" || return 1
    state="$(jq -cn --arg dir "$dir" --arg port "$BCS_PORT" --arg prefix "${OPENCLAW_PROFILE_PREFIX-.openclaw-}" \
        '{dir:$dir, port:$port, prefix:$prefix, bots:{}}')" || return 1
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime lifecycle; do
        [ -n "$profile" ] || continue
        session_file="$(bcs_bot_profile_dir "$profile")/.bcs/session.json"
        if [ -e "${session_file%/*}/purge-pending.json" ] || [ -L "${session_file%/*}/purge-pending.json" ]; then
            log_error "${profile} (${lifecycle}): pending purge; retry purge before starting" >&2
            return 1
        fi
        # null means absent. Keep token-only historical sessions distinct (empty
        # UUID); they must still pass onboard and cannot authorize a retry.
        uuid=null
        if [ -e "$session_file" ] || [ -L "$session_file" ]; then
            if [ ! -f "$session_file" ] || [ -L "$session_file" ] || ! uuid="$(jq -cse '
                select(length == 1) | .[0] | select(.token | type == "string" and test("\\S"))
                | (.bot_uuid // "") | select(type == "string")' "$session_file" 2>/dev/null)"; then
                log_error "${profile} (${lifecycle}): refusing to replace an unusable session" >&2
                return 1
            fi
        fi
        state="$(jq -c --arg profile "$profile" --arg name "$name" --arg runtime "$runtime" \
            --arg source "$source" --arg lifecycle "$lifecycle" --argjson uuid "$uuid" \
            '.bots[$profile] = {name:$name, runtime:$runtime, source:$source, lifecycle:$lifecycle, uuid:$uuid}' \
            <<< "$state")" || return 1
    done <<< "$specs"
    printf '%s\n' "$state"
}

bots_dynamic_preflight_existing_sessions() {
    local file state missing count
    file="$(bots_bootstrap_file)" || return 1
    state="$(bots_bootstrap_state)" || return 1
    missing="$(jq -r '[.bots | to_entries[] |
        select(.value.lifecycle == "resident" and .value.uuid == null) | .key] | join(" ")' <<< "$state")" || return 1
    count="$(jq '[.bots[] | select(.uuid != null)] | length' <<< "$state")" || return 1
    if [ -e "$file" ] || [ -L "$file" ]; then
        if [ ! -f "$file" ] || [ -L "$file" ] || [ "$count" -eq 0 ] || [ -z "$missing" ] ||
           ! jq -es --argjson expected "$state" '. == [$expected]' "$file" >/dev/null 2>&1; then
            log_error "Invalid first-start progress or changed bot identities; refusing to start: ${file}"
            return 1
        fi
    elif [ "$count" -gt 0 ] && [ -n "$missing" ]; then
        log_error "Partial dynamic bot sessions detected: missing resident profile(s): ${missing}."
        log_error "Refusing to start because that would create missing bot identities implicitly."
        return 1
    fi
    if [ "$count" -gt 0 ]; then
        log_info "Validating existing dynamic bot session tokens before starting gateways..."
        bots_dynamic_onboard existing "$missing" || return 1
    fi
    # Give the caller a baseline only for a fresh start or a verified retry.
    if [ -n "${1:-}" ] && [ -n "$missing" ]; then
        printf -v "$1" '%s' "$state"
    fi
}

bots_bootstrap_begin() {
    local before="$1" file current retry
    [ -n "$before" ] || return 0
    current="$(bots_bootstrap_state)" || return 1
    if [ "$current" != "$before" ]; then
        log_error "Bot sessions changed during preflight; refusing to start"
        return 1
    fi
    # Consume only after validation and snapshot succeed, before any runtime can
    # register another identity. A rollback issues a new, narrower checkpoint.
    retry="$(jq 'any(.bots[]; .uuid != null)' <<< "$before")" || return 1
    if [ "$retry" = true ]; then
        file="$(bots_bootstrap_file)" || return 1
        rm -- "$file" || return 1
    fi
}

bots_bootstrap_save() {
    local before="$1" file state partial
    file="$(bots_bootstrap_file)" || return 1
    state="$(bots_bootstrap_state)" || return 1
    # Only previously absent identities may have changed. In particular, a
    # missing historical session must never turn into permission to recreate it.
    if ! jq -e --argjson before "$before" '
        . as $now | ($before | .bots |= with_entries(
            if .value.uuid == null then .value.uuid = $now.bots[.key].uuid else . end
        )) == $now and all(.bots[]; .uuid != "")' <<< "$state" >/dev/null; then
        return 1
    fi
    partial="$(jq 'any(.bots[]; .uuid != null) and any(.bots[]; .lifecycle == "resident" and .uuid == null)' \
        <<< "$state")" || return 1
    [ "$partial" = true ] || return 0
    [ ! -e "$file" ] && [ ! -L "$file" ] || return 1
    (umask 077; set -C; printf '%s\n' "$state" > "$file") || return 1
    log_info "Saved partial first-start progress; retry start with the same bot profile directory."
}

bots_process_status() {
    local pid="$1" state
    kill -0 "$pid" 2>/dev/null || { printf 'gone\n'; return 0; }
    # A failed ps query is not proof of exit; keep polling or fail explicitly.
    if ! state="$(ps -o stat= -p "$pid" 2>/dev/null)"; then
        printf 'unknown\n'
        return 0
    fi
    state="${state//[[:space:]]/}"
    case "$state" in
        "") printf 'unknown\n' ;;
        Z*) printf 'zombie\n' ;;
        *) printf 'running\n' ;;
    esac
}

bots_process_running() {
    [ "$(bots_process_status "$1")" = running ]
}

bots_process_group_alive() {
    local pgid="$1" listing member state
    # A process group whose only remaining members are zombies cannot run or
    # write sessions any more. If ps cannot describe the group, keep treating
    # it as alive so the caller never saves progress while state is unknown.
    if ! listing="$(ps -eo pgid=,stat= 2>/dev/null)" || [ -z "$listing" ]; then
        return 0
    fi
    while read -r member state; do
        [ "${member//[[:space:]]/}" = "$pgid" ] || continue
        case "${state//[[:space:]]/}" in
            Z*) continue ;;
            *) return 0 ;;
        esac
    done <<< "$listing"
    return 1
}

bots_tracked_process_group() {
    local pid="$1" self_pgid pgid
    self_pgid="$(ps -o pgid= -p "$$" 2>/dev/null)" || self_pgid=""
    self_pgid="${self_pgid//[[:space:]]/}"
    pgid="$(ps -o pgid= -p "$pid" 2>/dev/null)" || pgid=""
    pgid="${pgid//[[:space:]]/}"
    case "$pgid" in
        ''|*[!0-9]*) pgid="" ;;
    esac
    if [ -n "$pgid" ]; then
        [ "$pgid" != "$self_pgid" ] && printf '%s\n' "$pgid" && return 0
        return 1
    fi
    # start_in_detached_session() creates a new session, so the recorded
    # launcher PID is also the process group ID after the launcher exits.
    if [[ "$pid" =~ ^[1-9][0-9]*$ ]] && [ "$pid" != "$self_pgid" ]; then
        printf '%s\n' "$pid"
        return 0
    fi
    return 1
}

bots_process_descendants() {
    local root="$1"
    ps -eo pid=,ppid= 2>/dev/null | awk -v root="$root" '
        { children[$2] = children[$2] " " $1 }
        END {
            n = 1; queue[1] = root
            for (i = 1; i <= n; i++) {
                p = queue[i]
                split(children[p], arr, " ")
                for (j in arr) {
                    if (arr[j] != "") queue[++n] = arr[j]
                }
            }
            for (i = 2; i <= n; i++) print queue[i]
        }
    '
}

bots_tracked_targets_alive() {
    local pid="$1" pgid="$2" descendants="$3" candidate status
    if [ -n "$pgid" ] && kill -0 -- "-$pgid" 2>/dev/null; then
        if bots_process_group_alive "$pgid"; then
            return 0
        fi
    fi
    for candidate in "$pid" $descendants; do
        status="$(bots_process_status "$candidate")"
        case "$status" in
            gone|zombie) ;;
            *) return 0 ;;
        esac
    done
    return 1
}

bots_signal_tracked() {
    local signal="$1" pid="$2" pgid="$3" descendants="$4" candidate
    if [ -n "$pgid" ]; then
        kill "-$signal" -- "-$pgid" 2>/dev/null || true
    fi
    for candidate in "$pid" $descendants; do
        kill "-$signal" "$candidate" 2>/dev/null || true
    done
}

bots_stop_tracked_process() {
    local pid="$1" label="${2:-process}" waited=0 pgid="" descendants=""
    if [[ ! "$pid" =~ ^[1-9][0-9]*$ ]]; then
        log_error "${label}: invalid PID: ${pid}"
        return 1
    fi
    pgid="$(bots_tracked_process_group "$pid")" || pgid=""
    descendants="$(bots_process_descendants "$pid")" || descendants=""
    if ! bots_tracked_targets_alive "$pid" "$pgid" "$descendants"; then
        wait "$pid" 2>/dev/null || true
        return 0
    fi
    bots_signal_tracked TERM "$pid" "$pgid" "$descendants"
    while [ "$waited" -lt 5 ]; do
        if ! bots_tracked_targets_alive "$pid" "$pgid" "$descendants"; then
            wait "$pid" 2>/dev/null || true
            return 0
        fi
        sleep 1
        waited=$((waited + 1))
    done
    log_warn "${label} did not exit after SIGTERM; force killing PID ${pid}${pgid:+ (PGID ${pgid})}"
    bots_signal_tracked KILL "$pid" "$pgid" "$descendants"
    waited=0
    while [ "$waited" -lt 5 ]; do
        if ! bots_tracked_targets_alive "$pid" "$pgid" "$descendants"; then
            wait "$pid" 2>/dev/null || true
            return 0
        fi
        sleep 1
        waited=$((waited + 1))
    done
    log_error "${label} is still running (PID: ${pid}${pgid:+, PGID ${pgid}})"
    return 1
}

bots_dynamic_stop_started_openclaw() {
    local name profile port source summary domains skills scopes runtime lifecycle failed=false pid
    if [ "${#BOTS_DYNAMIC_STARTED_PIDS[@]}" -gt 0 ]; then
        for pid in "${BOTS_DYNAMIC_STARTED_PIDS[@]}"; do
            if ! bots_stop_tracked_process "$pid" "OpenClaw gateway"; then
                failed=true
            fi
        done
    fi
    while IFS=$'\t' read -r name profile port source summary domains skills scopes runtime lifecycle; do
        [ "$runtime" = openclaw ] || continue
        if bots_dynamic_runtime_matches "$name" "$profile" "$port" "$source"; then
            stop_port_processes_if_owned "$port" "${PROJECT_ROOT}" "${name} OpenClaw bot" || failed=true
        fi
        if port_is_listening "$port"; then
            log_error "Cannot confirm ${name} OpenClaw bot stopped on port ${port}"
            failed=true
        fi
    done < <(bots_dynamic_specs)
    [ "$failed" = false ]
}

bots_dynamic_rollback_start() {
    local snapshot="$1" rule_host_started="$2" before="$3"
    if [ "$rule_host_started" = true ] && ! bots_dynamic_stop_rule_host; then
        log_error "Failed to stop the rule host during startup rollback"
        return 1
    fi
    if ! bots_dynamic_stop_started_openclaw; then
        log_error "Failed to stop OpenClaw gateways during startup rollback"
        return 1
    fi
    if ! bots_restore_session_snapshot "$snapshot"; then
        log_error "Failed to restore bot sessions; backup retained at $(bots_session_snapshot_dir "$snapshot")"
        return 1
    fi
    bots_remove_session_snapshot "$snapshot"
    if [ -n "$before" ] && ! bots_bootstrap_save "$before"; then
        log_error "Failed to save first-start progress; verify bot identities before retrying"
        return 1
    fi
}
