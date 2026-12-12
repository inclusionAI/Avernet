#!/usr/bin/env bash
set -euo pipefail

# Cover the optional multi-site deployment using the public Cell interfaces.
# Build-time processes must not contribute to the runtime coverage report.
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export CARGO_TARGET_DIR="$PWD/target/cov-e2e/llvm-cov-target"
export CARGO_INCREMENTAL=0
export CARGO_PROFILE_DEV_DEBUG=line-tables-only
export RUSTFLAGS="-Cinstrument-coverage -Clink-dead-code"
mkdir -p "$CARGO_TARGET_DIR" target/tmp
export LLVM_PROFILE_FILE="$PWD/target/tmp/cell-build-%m-%p.profraw"
export BCS_CELL_E2E_PROFILE="$CARGO_TARGET_DIR/cell-runtime-%m-%p.profraw"
# Cargo uses the runner only for the test executable, after compilation.
cargo test --locked -p bcs-dist-gateway-http --test cell_failover \
    --config 'target."cfg(all())".runner = ["bash", "-c", "exec env LLVM_PROFILE_FILE=\"$BCS_CELL_E2E_PROFILE\" \"$@\"", "cell-e2e"]'
