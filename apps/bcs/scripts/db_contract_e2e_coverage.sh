#!/usr/bin/env bash
set -euo pipefail

# Cover the database error-contract lines the SQLite e2e stack cannot execute
# through its public HTTP surface alone, via the repository's own
# integration-test targets (same runner pattern as cell_e2e_coverage.sh):
#
#   bcs-db-api --lib
#       DbError lock-wait classification over the documented mysql_async and
#       mysql CLI error-header shapes (src/error_tests.rs): the live SQLite
#       stack never produces MySQL-formatted driver errors, so these branches
#       are unreachable from any e2e story or companion process.
#   bcs-db-local --test begin_busy_regression
#       A real file-backed busy BEGIN mints DbError::LockWaitTimeoutRolledBack
#       inside LocalSqliteDbPlugin itself.
#   bcs-session-store --test conformance_session_repo
#       The session-insert lock-wait retry contract (rollback-confirmed retry
#       once, plain duplicate-key and failed-rollback errors keep the original
#       error), through MySqlSessionStore::sqlite.
#   bcs-edge-permission-store --test directed_busy_lock
#       Busy-write-lock classification through the directed store: the retry
#       filter's is_duplicate_key and the db_error_kind diagnostics both see
#       the wrapped marker.
#
# Build-time processes must not contribute to the runtime coverage report.
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export CARGO_TARGET_DIR="$PWD/target/cov-e2e/llvm-cov-target"
export CARGO_INCREMENTAL=0
export CARGO_PROFILE_DEV_DEBUG=line-tables-only
export RUSTFLAGS="-Cinstrument-coverage -Clink-dead-code"
export BCS_DB_E2E_PROFILE="$CARGO_TARGET_DIR/db-contract-runtime-%m-%p.profraw"
mkdir -p "$CARGO_TARGET_DIR" target/tmp
export LLVM_PROFILE_FILE="$PWD/target/tmp/db-contract-build-%m-%p.profraw"
run_db_contract_suite() {
  # Cargo uses the runner only for the test executable, after compilation.
  cargo test --locked -p "$1" "${@:2}" \
    --config 'target."cfg(all())".runner = ["bash", "-c", "exec env LLVM_PROFILE_FILE=\"$BCS_DB_E2E_PROFILE\" \"$@\"", "db-contract-e2e"]'
}
run_db_contract_suite bcs-db-api --lib
run_db_contract_suite bcs-db-local --test begin_busy_regression
run_db_contract_suite bcs-session-store --test conformance_session_repo
run_db_contract_suite bcs-edge-permission-store --test directed_busy_lock
