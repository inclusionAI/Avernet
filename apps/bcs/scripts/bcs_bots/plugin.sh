# shellcheck shell=bash
# Sourced by ../start_bcs_bots.sh: profile cleanup and BCN plugin build/link.

_bcs_bot_path_has_symlink() {
    local target="$1" stop="${2:-}"
    [ -n "$target" ] && [ "$target" != / ] || return 0
    case "/$target/" in
        */../*) return 0 ;;
    esac
    local cur="$target"
    while [ "$cur" != / ] && [ "${cur%/}" != "$cur" ]; do
        cur="${cur%/}"
    done
    if [ -n "$stop" ]; then
        case "/$stop/" in
            */../*) return 0 ;;
        esac
        while [ "$stop" != / ] && [ "${stop%/}" != "$stop" ]; do
            stop="${stop%/}"
        done
        [ -L "$stop" ] && return 0
    fi
    [ -n "$cur" ] && [ "$cur" != / ] || return 0
    while [ -n "$cur" ] && [ "$cur" != / ]; do
        [ -L "$cur" ] && return 0
        [ -n "$stop" ] && [ "$cur" = "$stop" ] && break
        local parent="${cur%/*}"
        [ "$parent" != "$cur" ] || break
        cur="$parent"
    done
    return 1
}

_bcs_bot_dir_tree_writable() {
    local dir="$1" entry
    [ -r "$dir" ] && [ -w "$dir" ] && [ -x "$dir" ] || return 1
    for entry in "$dir"/* "$dir"/.[!.]* "$dir"/..?*; do
        [ -e "$entry" ] || [ -L "$entry" ] || continue
        if [ -d "$entry" ] && [ ! -L "$entry" ]; then
            _bcs_bot_dir_tree_writable "$entry" || return 1
        fi
    done
    return 0
}

_bcs_bot_path_allows_recursive_deletion() {
    local target="$1" label="$2" parent probe=""
    if [ ! -e "$target" ] && [ ! -L "$target" ]; then
        return 0
    fi
    parent="$(dirname "$target")"
    if [ ! -d "$parent" ] || [ ! -w "$parent" ] || [ ! -x "$parent" ]; then
        fail "Refusing to clean ${label}: parent directory is not writable/searchable: ${parent}"
        return 1
    fi
    if ! probe="$(mktemp "${parent}/.bcs-bots-rm-preflight.XXXXXX" 2>/dev/null)"; then
        fail "Refusing to clean ${label}: parent directory is not writable: ${parent}"
        return 1
    fi
    rm -f -- "$probe" || {
        fail "Refusing to clean ${label}: failed to remove preflight probe in ${parent}"
        return 1
    }
    if [ -L "$target" ] || [ ! -d "$target" ]; then
        return 0
    fi
    if [ ! -r "$target" ] || [ ! -w "$target" ] || [ ! -x "$target" ]; then
        fail "Refusing to clean ${label}: directory is not readable/writable/searchable: ${target}"
        return 1
    fi
    if ! probe="$(mktemp "${target}/.bcs-bots-rm-preflight.XXXXXX" 2>/dev/null)"; then
        fail "Refusing to clean ${label}: directory is not writable: ${target}"
        return 1
    fi
    rm -f -- "$probe" || {
        fail "Refusing to clean ${label}: failed to remove preflight probe in ${target}"
        return 1
    }
    if ! _bcs_bot_dir_tree_writable "$target"; then
        fail "Refusing to clean ${label}: nested directory is not readable/writable/searchable under ${target}"
        return 1
    fi
    return 0
}

clean_profiles() {
    info "Cleaning profile directories..."
    local profile_root="${OPENCLAW_PROFILE_ROOT:-$HOME}"
    local workspace_root="${OPENCLAW_WORKSPACE_ROOT:-$BOTS_BASE_DIR}"
    local profile_stop="$profile_root"
    local workspace_stop="$workspace_root"
    if [ -n "${STANDALONE_OPENCLAW_ROOT:-}" ]; then
        if _bcs_bot_path_has_symlink "${STANDALONE_OPENCLAW_ROOT}" "${STANDALONE_OPENCLAW_ROOT}"; then
            fail "Refusing to clean unsafe STANDALONE_OPENCLAW_ROOT: ${STANDALONE_OPENCLAW_ROOT}"
            return 1
        fi
        case "${profile_root%/}/" in
            "${STANDALONE_OPENCLAW_ROOT%/}/"*) profile_stop="${STANDALONE_OPENCLAW_ROOT}" ;;
        esac
        case "${workspace_root%/}/" in
            "${STANDALONE_OPENCLAW_ROOT%/}/"*) workspace_stop="${STANDALONE_OPENCLAW_ROOT}" ;;
        esac
    fi
    if _bcs_bot_path_has_symlink "$profile_root" "$profile_stop"; then
        fail "Refusing to clean unsafe bot profile root: ${profile_root}"
        return 1
    fi
    if _bcs_bot_path_has_symlink "$workspace_root" "$workspace_stop"; then
        fail "Refusing to clean unsafe bot workspace root: ${workspace_root}"
        return 1
    fi
    local bot_specs=(
        "$BOT1_ID:$BOT1_PROFILE:$BOT1_PROFILE_SOURCE"
        "$BOT2_ID:$BOT2_PROFILE:$BOT2_PROFILE_SOURCE"
        "$BOT3_ID:$BOT3_PROFILE:$BOT3_PROFILE_SOURCE"
        "$BOT4_ID:$BOT4_PROFILE:$BOT4_PROFILE_SOURCE"
        "$BOT5_ID:$BOT5_PROFILE:$BOT5_PROFILE_SOURCE"
    )
    local spec bot_id profile profile_source rest profile_dir workspace_dir
    for spec in "${bot_specs[@]}"; do
        bot_id="${spec%%:*}"
        rest="${spec#*:}"
        profile="${rest%%:*}"
        profile_source="${rest#*:}"
        profile_dir="$(profile_dir_for "$profile")"
        workspace_dir="$(workspace_dir_for "$bot_id" "$profile" "$profile_source")"
        if _bcs_bot_path_has_symlink "$profile_dir" "$profile_stop"; then
            fail "Refusing to clean unsafe bot profile directory: ${profile_dir}"
            return 1
        fi
        if _bcs_bot_path_has_symlink "$workspace_dir" "$workspace_stop"; then
            fail "Refusing to clean unsafe bot workspace directory: ${workspace_dir}"
            return 1
        fi
        _bcs_bot_path_allows_recursive_deletion "$profile_dir" "${bot_id} bot profile directory" || return 1
        _bcs_bot_path_allows_recursive_deletion "$workspace_dir" "${bot_id} bot workspace directory" || return 1
    done
    for spec in "${bot_specs[@]}"; do
        bot_id="${spec%%:*}"
        rest="${spec#*:}"
        profile="${rest%%:*}"
        profile_source="${rest#*:}"
        rm -rf -- "$(profile_dir_for "$profile")" || return 1
        rm -rf -- "$(workspace_dir_for "$bot_id" "$profile" "$profile_source")" || return 1
    done
    pass "Profile directories cleaned"
}

# ============================================================================
# Link BCN Plugin
# ============================================================================

bcn_plugin_needs_build() {
    local plugin_load_dir="$1"
    local dist_file="$plugin_load_dir/dist/esm/index.js"

    if [ ! -f "$dist_file" ]; then
        return 0
    fi
    if [ ! -d "$plugin_load_dir/node_modules" ] && [ ! -d "$BCN_PLUGIN_SRC_DIR/node_modules" ]; then
        return 0
    fi
    if [ -d "$BCN_PLUGIN_SRC_DIR/src" ]; then
        local newer_source
        newer_source=$(find "$BCN_PLUGIN_SRC_DIR/src" -type f -name '*.ts' -newer "$dist_file" -print -quit)
        if [ -n "$newer_source" ]; then
            return 0
        fi
    fi
    return 1
}

link_bcn_plugin() {
    local project_bcn_path="$BCN_PLUGIN_LOAD_DIR"

    # Ensure openclaw.plugin.json exists at plugin root (not just in dist/)
    # OpenClaw infers plugin id from the entry file's parent directory name.
    # Without a root-level manifest, it sees "dist/index.js" and guesses id="dist".
    if [ ! -f "$project_bcn_path/openclaw.plugin.json" ] && [ -f "$project_bcn_path/dist/openclaw.plugin.json" ]; then
        cp "$project_bcn_path/dist/openclaw.plugin.json" "$project_bcn_path/openclaw.plugin.json"
        pass "Copied openclaw.plugin.json to plugin root"
    fi

    # Ensure package.json exists at plugin root to declare the entry point
    if [ ! -f "$project_bcn_path/package.json" ]; then
        cat > "$project_bcn_path/package.json" << 'PKGJSON'
{
  "name": "@avernet-plugin/openclaw-channel-bcn",
  "version": "0.1.0",
  "main": "dist/index.js",
  "private": true
}
PKGJSON
        pass "Created package.json at plugin root"
    fi

    # Build BCN plugin when outputs are missing or TypeScript sources are newer.
    if [ "$BCN_PLUGIN_SOURCE" != "npm" ] && [ -d "$BCN_PLUGIN_SRC_DIR" ]; then
        if bcn_plugin_needs_build "$project_bcn_path"; then
            info "Building BCN plugin..."
            local npm_cmd="npm"
            command -v "$npm_cmd" >/dev/null 2>&1 || fail "npm was not found; install Node.js with npm before building the BCN plugin"
            if (cd "$BCN_PLUGIN_SRC_DIR" && "$npm_cmd" install && "$npm_cmd" run build); then
                # Touch dist so its mtime is newer than all source files,
                # preventing repeated rebuilds when output content is unchanged.
                touch "$project_bcn_path/dist/esm/index.js" 2>/dev/null || true
                pass "BCN plugin built"
            else
                fail "Failed to build BCN plugin"
            fi
        else
            pass "BCN plugin already built, skipping"
        fi
    fi

    # Link BCN plugin to user extensions directory
    local user_ext_dir="$OPENCLAW_EXTENSIONS_ROOT"
    local user_bcn_link="$user_ext_dir/openclaw-channel-bcn"

    if [ "$project_bcn_path" = "$user_bcn_link" ]; then
        pass "BCN plugin already at extensions path: $user_bcn_link"
        return 0
    fi

    if [ ! -d "$user_ext_dir" ]; then
        mkdir -p "$user_ext_dir"
    fi

    if [ -L "$user_bcn_link" ]; then
        local current_target=$(readlink "$user_bcn_link")
        if [ "$current_target" = "$project_bcn_path" ]; then
            pass "BCN plugin already linked at $user_bcn_link"
        elif [ "$OPENCLAW_EXTENSIONS_REPLACE_LINKS" = "1" ]; then
            rm -f "$user_bcn_link"
            ln -s "$project_bcn_path" "$user_bcn_link"
            pass "BCN plugin relinked: $user_bcn_link -> $project_bcn_path"
        else
            warn "BCN plugin link points elsewhere, keeping: $user_bcn_link -> $current_target"
            warn "Current run still loads plugin directly from: $project_bcn_path"
        fi
    elif [ -d "$user_bcn_link" ]; then
        if [ "$OPENCLAW_EXTENSIONS_REPLACE_LINKS" = "1" ]; then
            fail "BCN plugin path exists as a directory: $user_bcn_link"
        else
            warn "BCN plugin path exists as a directory, keeping: $user_bcn_link"
            warn "Current run still loads plugin directly from: $project_bcn_path"
        fi
    else
        ln -s "$project_bcn_path" "$user_bcn_link"
        pass "BCN plugin linked: $user_bcn_link -> $project_bcn_path"
    fi
}
