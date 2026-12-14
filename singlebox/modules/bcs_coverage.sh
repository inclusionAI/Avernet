#!/usr/bin/env bash
# Shared instrumented build and deferred prebuild join.
# 编译插编 bcs 到 target/cov-e2e/llvm-cov-target/ 并 export BCS_BIN/LLVM_PROFILE_FILE。
# 由 --with-bcs-coverage 触发;缓存:已存在则 skip 编译。
#
# 路径布局:cargo llvm-cov report 从 <CARGO_TARGET_DIR>/llvm-cov-target/ 读 profraw
# 和对象文件。故 build 时 CARGO_TARGET_DIR 必须 = target/cov-e2e/llvm-cov-target,
# 使 bcs 落 .../llvm-cov-target/debug/bcs,profraw 也落 .../llvm-cov-target/*.profraw,
# 与对象同层,report 一搜就对。
prepare_bcs_coverage_bin() {
    local cov_root="$BCS_DIR/target/cov-e2e"
    local cov_dir="$cov_root/llvm-cov-target"
    local cov_bin="$cov_dir/debug/bcs"

    # The coverage runner owns this build. Defer its join until BCS startup,
    # letting setup and early services overlap without using stale binaries.
    if [[ -n "${BCS_COVERAGE_PREBUILD_STATUS:-}" ]]; then
        export BCS_BIN="$cov_bin"
        export BCS_CLI_BIN="$cov_dir/debug/bcs-cli"
        export LLVM_PROFILE_FILE="$cov_dir/bcs-%m-%p.profraw"
        return 0
    fi

    # 环境校验:cargo-llvm-cov + llvm-tools(rustup component list --installed
    # 输出带 target 后缀,如 llvm-tools-x86_64-apple-darwin,用 ^llvm-tools 匹配)
    if ! command -v cargo-llvm-cov >/dev/null 2>&1; then
        log_error "cargo-llvm-cov not installed. Run: cargo install cargo-llvm-cov --locked"
        exit 1
    fi
    if ! rustup component list --installed 2>/dev/null | grep -q '^llvm-tools'; then
        log_error "llvm-tools component not installed. Run: rustup component add llvm-tools"
        exit 1
    fi

    # The panel dist is gitignored and may be missing or stale. Always rebuild
    # it before the coverage stack copies runtime assets, then fail here rather
    # than later as a manifest download 404.
    log_info "Building BCS panel asset for coverage..."
    if ! ( build_bcs_panel_asset ); then
        log_error "Failed to build BCS panel asset for coverage"
        return 1
    fi
    if [[ ! -f "${BCS_PANEL_ASSET_DIR}/dist/index.umd.js" ]]; then
        log_error "BCS panel build completed without expected artifact: ${BCS_PANEL_ASSET_DIR}/dist/index.umd.js"
        return 1
    fi

    # Keep the profraw dir present even on a cache hit (it may have been pruned).
    mkdir -p "$cov_dir"

    if [[ ! -x "$cov_bin" ]] || [[ "${BCS_COVERAGE_FORCE_REBUILD:-0}" == "1" ]]; then
        if [[ "${BCS_COVERAGE_FORCE_REBUILD:-0}" == "1" ]]; then
            log_info "Force-rebuilding instrumented bcs (BCS_COVERAGE_FORCE_REBUILD=1)..."
        else
            log_info "Building instrumented bcs for coverage (target/cov-e2e/llvm-cov-target)..."
        fi
        (
            cd "$BCS_DIR"
            # Manually set RUSTFLAGS to instrument the cargo build. Don't use
            # `source <(cargo llvm-cov show-env)` + a bare `cargo build` —
            # cargo-llvm-cov 0.8.x's wrapper only injects instrumentation flags
            # for `cargo llvm-cov <subcommand>`, so a bare build yields a binary
            # with zeroed __llvm_profile symbols that writes no profraw.
            # -Clink-dead-code keeps LLVM's uncalled functions so line coverage
            # attribution has the full function table.
            # LLVM_PROFILE_FILE here redirects profraw emitted during the build
            # itself (build scripts / proc-macros run instrumented but without a
            # profile path, defaulting to default-*.profraw in each crate's
            # cwd). Pointing it at target/tmp keeps the source tree clean; those
            # build-time profiles are excluded from the report anyway (--package
            # bcs). Runtime profraw (the bcs binary) is controlled by the
            # LLVM_PROFILE_FILE set later for actual runs.
            export RUSTFLAGS="-Cinstrument-coverage -Clink-dead-code"
            export CARGO_INCREMENTAL=0
            export CARGO_PROFILE_DEV_DEBUG=line-tables-only
            export CARGO_TARGET_DIR="$cov_dir"
            local build_tmp="$BCS_DIR/target/tmp"
            mkdir -p "$build_tmp"
            export LLVM_PROFILE_FILE="$build_tmp/build-%m-%p.profraw"
            cargo build --workspace --features bcs/a2a-http-e2e
        ) || { log_error "coverage build failed"; exit 1; }
    else
        log_info "Reusing cached instrumented bcs: $cov_bin"
    fi

    export BCS_BIN="$cov_bin"
    export BCS_CLI_BIN="$cov_dir/debug/bcs-cli"
    export LLVM_PROFILE_FILE="$cov_dir/bcs-%m-%p.profraw"
}

bcs_coverage_prebuild_pending() {
    [[ -n "${BCS_COVERAGE_PREBUILD_STATUS:-}" ]] || return 1
    if [[ -f "$BCS_COVERAGE_PREBUILD_STATUS" ]]; then
        [[ "$(cat "$BCS_COVERAGE_PREBUILD_STATUS" 2>/dev/null || true)" == "0" ]]
        return $?
    fi
    [[ -n "${BCS_COVERAGE_PREBUILD_PID:-}" ]] && kill -0 "$BCS_COVERAGE_PREBUILD_PID" 2>/dev/null
}

wait_bcs_coverage_prebuild() {
    [[ -n "${BCS_COVERAGE_PREBUILD_STATUS:-}" ]] || return 0
    while [[ ! -f "$BCS_COVERAGE_PREBUILD_STATUS" ]]; do
        if ! kill -0 "${BCS_COVERAGE_PREBUILD_PID:-}" 2>/dev/null; then
            log_error "BCS coverage prebuild exited without a result"
            return 1
        fi
        sleep 0.1
    done
    local status
    status="$(cat "$BCS_COVERAGE_PREBUILD_STATUS")"
    if [[ "$status" != 0 ]]; then
        cat "${BCS_COVERAGE_PREBUILD_LOG}" >&2
        log_error "BCS coverage prebuild failed (status=$status)"
        return 1
    fi
    if [[ ! -x "$BCS_BIN" || ! -x "$BCS_CLI_BIN" ]]; then
        log_error "BCS coverage prebuild did not produce required binaries"
        return 1
    fi
}
