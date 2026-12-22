"""Exercise startup concurrency and owned-process cleanup without live services."""
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[3]
SUPERVISOR = ROOT / 'singlebox/ci/bcs_coverage_prebuild.py'


def run_shell(source, tmp_path, **extra):
    return subprocess.run(['bash', '-c', source], cwd=tmp_path,
                          env={**os.environ, 'CASE_ROOT': str(tmp_path), **extra},
                          text=True, capture_output=True, timeout=15)


def wait_file(path, process):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if path.exists():
            return
        assert process.poll() is None, process.communicate()
        time.sleep(.02)
    raise AssertionError(f'missing {path}')


def assert_stopped(pid):
    state = subprocess.run(['ps', '-p', str(pid), '-o', 'stat='], capture_output=True,
                           text=True).stdout.strip()
    assert not state or state.startswith('Z'), (pid, state)


@pytest.mark.parametrize('failure', ['', 'bot3'])
def test_detached_bots_overlap_and_rollback_only_new_gateways(tmp_path, failure):
    source = (ROOT / 'apps/bcs/scripts/start_bcs_bots.sh').read_text()
    functions = source[source.index('start_detached_bots_parallel() {'):
                       source.index('# ============================================================================\n# Main')]
    script = functions + r'''
set -euo pipefail
LOG_DIR="$CASE_ROOT"
fail() { echo "$*" >&2; }
bot_start_specs=(bot1:p:1:s bot2:p:2:s bot3:p:3:s bot4:p:4:s bot5:p:5:s)
start_openclaw() {
    touch "$CASE_ROOT/$1.started"
    # All five must have entered before any branch is allowed to finish.
    for attempt in {1..200}; do
        [ "$(find "$CASE_ROOT" -name '*.started' | wc -l | tr -d ' ')" = 5 ] && break
        sleep .01
    done
    [ "$(find "$CASE_ROOT" -name '*.started' | wc -l | tr -d ' ')" = 5 ] || return 80
    if [ "$1" = bot1 ]; then
        echo "$REUSED_PID"
    else
        sleep 60 &
        echo "$!" > "$CASE_ROOT/$1.child"
        echo "$!"
    fi
    echo "log-$1" >&2
    [ "$1" != "$FAIL_BOT" ]
}
start_detached_bots_parallel
'''
    reused = subprocess.Popen(['sleep', '60'])
    try:
        result = run_shell(script, tmp_path, FAIL_BOT=failure, REUSED_PID=str(reused.pid))
        assert result.returncode == (1 if failure else 0), result.stdout + result.stderr
        assert [line for line in result.stdout.splitlines() if line.startswith('log-')] == [
            f'log-bot{i}' for i in range(1, 6)]
        assert reused.poll() is None
        if failure:
            for path in tmp_path.glob('*.child'):
                assert_stopped(int(path.read_text()))
    finally:
        reused.terminate()
        reused.wait()
        for path in tmp_path.glob('*.child'):
            try:
                os.kill(int(path.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_detached_bots_rollback_kills_respawned_gateway_process_tree(tmp_path):
    """Rollback must kill respawned gateway grandchildren, not just launchers."""
    source = (ROOT / 'apps/bcs/scripts/start_bcs_bots.sh').read_text()
    functions = source[source.index('start_detached_bots_parallel() {'):
                       source.index('# ============================================================================\n# Main')]
    script = functions + r'''
set -euo pipefail
LOG_DIR="$CASE_ROOT"
fail() { echo "$*" >&2; }
bot_start_specs=(bot1:p:1:s bot2:p:2:s)
start_openclaw() {
    if [ "$1" = bot1 ]; then
        bash -c 'sleep 60 & echo $! > "$1/bot1.gateway"; echo $$ > "$1/bot1.launcher"; wait' _ "$CASE_ROOT" &
        echo "$!"
        for attempt in {1..200}; do
            [ -f "$CASE_ROOT/bot1.gateway" ] && break
            sleep .01
        done
        [ -f "$CASE_ROOT/bot1.gateway" ] || return 81
        return 0
    fi
    for attempt in {1..200}; do
        [ -f "$CASE_ROOT/bot1.gateway" ] && break
        sleep .01
    done
    return 1
}
start_detached_bots_parallel
'''
    try:
        result = run_shell(script, tmp_path)
        assert result.returncode == 1, result.stdout + result.stderr
        for name in ('bot1.launcher', 'bot1.gateway'):
            assert_stopped(int((tmp_path / name).read_text()))
    finally:
        for name in ('bot1.launcher', 'bot1.gateway'):
            path = tmp_path / name
            if path.exists():
                try:
                    os.kill(int(path.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_all_start_term_during_parallel_tail_cancels_workers_and_rolls_back(tmp_path):
    """Direct `start all` receiving TERM during parallel tail cleans workers and rolls back."""
    script = f'source {shlex.quote(str(ROOT / "singlebox/modules/all.sh"))}\n' + r'''
set -euo pipefail
LOG_DIR="$CASE_ROOT"
check_prereqs_for_services() { :; }
log_info() { :; }
log_warn() { :; }
log_error() { echo "$*" >&2; }
print_local_stack_ready_banner() { touch "$CASE_ROOT/banner"; }
for svc in baas backend bcsfuse bcs bots gateway; do
    eval "${svc}_start() { echo start-$svc >> \"\$CASE_ROOT/events\"; }"
    eval "${svc}_stop() { echo stop-$svc >> \"\$CASE_ROOT/events\"; }"
done
demo_bot_start() { sleep 60 & echo $! > "$CASE_ROOT/demo.child"; wait; }
frontend_start() { sleep 60 & echo $! > "$CASE_ROOT/frontend.child"; wait; }
demo_bot_stop() { echo stop-demo_bot >> "$CASE_ROOT/events"; }
frontend_stop() { echo stop-frontend >> "$CASE_ROOT/events"; }
all_start
'''
    process = subprocess.Popen(
        ['bash', '-c', script],
        cwd=tmp_path,
        env={**os.environ, 'CASE_ROOT': str(tmp_path)},
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        wait_file(tmp_path / 'demo.child', process)
        wait_file(tmp_path / 'frontend.child', process)
        process.terminate()
        rc = process.wait(timeout=10)
        assert rc == 143, (rc, process.stdout.read(), process.stderr.read())
        for name in ('demo.child', 'frontend.child'):
            assert_stopped(int((tmp_path / name).read_text()))
        events = (tmp_path / 'events').read_text().splitlines()
        assert events[-8:] == [f'stop-{s}' for s in (
            'frontend', 'demo_bot', 'gateway', 'bots', 'bcs', 'bcsfuse', 'backend', 'baas')]
        assert not (tmp_path / 'banner').exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        for name in ('demo.child', 'frontend.child'):
            path = tmp_path / name
            if path.exists():
                try:
                    os.kill(int(path.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass


@pytest.mark.parametrize('failed', ['', 'demo_bot', 'frontend'])
def test_all_start_parallel_tail_and_complete_rollback(tmp_path, failed):
    script = f'source {shlex.quote(str(ROOT / "singlebox/modules/all.sh"))}\n' + r'''
set -euo pipefail
LOG_DIR="$CASE_ROOT"
check_prereqs_for_services() { :; }
log_info() { :; }
log_warn() { :; }
log_error() { echo "$*" >&2; }
print_local_stack_ready_banner() { touch "$CASE_ROOT/banner"; }
for svc in baas backend bcsfuse bcs bots gateway; do
    eval "${svc}_start() { echo start-$svc >> \"\$CASE_ROOT/events\"; }"
    eval "${svc}_stop() { echo stop-$svc >> \"\$CASE_ROOT/events\"; }"
done
branch() {
    local svc="$1" other="$2"
    touch "$CASE_ROOT/$svc.started"
    for attempt in {1..200}; do
        [ -f "$CASE_ROOT/$other.started" ] && break
        sleep .01
    done
    [ -f "$CASE_ROOT/$other.started" ] || return 80
    touch "$CASE_ROOT/$svc.finished"
    [ "$svc" != "$FAILED" ] || return 17
}
demo_bot_start() { branch demo_bot frontend; }
frontend_start() { branch frontend demo_bot; }
demo_bot_stop() { echo stop-demo_bot >> "$CASE_ROOT/events"; }
frontend_stop() { echo stop-frontend >> "$CASE_ROOT/events"; }
demo_bot_ready() { test -f "$CASE_ROOT/frontend.finished"; }
frontend_ready() { test -f "$CASE_ROOT/demo_bot.finished"; }
all_start
'''
    result = run_shell(script, tmp_path, FAILED=failed)
    assert result.returncode == (17 if failed else 0), result.stdout + result.stderr
    events = (tmp_path / 'events').read_text().splitlines()
    if failed:
        assert events[-8:] == [f'stop-{s}' for s in (
            'frontend', 'demo_bot', 'gateway', 'bots', 'bcs', 'bcsfuse', 'backend', 'baas')]
        assert not (tmp_path / 'banner').exists()
    else:
        assert (tmp_path / 'banner').exists()


@pytest.mark.parametrize('code', [0, 23])
def test_prebuild_result_timing_and_failure(tmp_path, code):
    status = tmp_path / 'build.status'
    result = subprocess.run([sys.executable, str(SUPERVISOR), str(status),
                             'bash', '-c', f'exit {code}'], capture_output=True, timeout=10)
    assert result.returncode == code
    assert status.read_text().strip() == str(code)
    timing = json.loads(status.with_suffix('.timing.json').read_text())
    assert timing['exit_code'] == code
    assert timing['overlaps'] == ['stack_setup', 'stack_start']


def test_prebuild_term_kills_and_reaps_build_tree(tmp_path):
    status = tmp_path / 'build.status'
    script = 'sleep 60 & echo $! > "$1/child"; echo $$ > "$1/leader"; wait'
    process = subprocess.Popen([sys.executable, str(SUPERVISOR), str(status),
                                'bash', '-c', script, 'test', str(tmp_path)])
    try:
        wait_file(tmp_path / 'leader', process)
        process.terminate()
        assert process.wait(timeout=10) == 143
        assert status.read_text().strip() == '143'
        for name in ('leader', 'child'):
            assert_stopped(int((tmp_path / name).read_text()))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_coverage_join_fails_closed_before_bcs_start(tmp_path):
    status = tmp_path / 'prebuild.status'
    log = tmp_path / 'prebuild.log'
    log.write_text('cargo failed with diagnostic\n')
    script = f'source {ROOT}/singlebox/modules/bcs_coverage.sh\n' + r'''
log_error() { echo "$*" >&2; }
BCS_COVERAGE_PREBUILD_STATUS="$CASE_ROOT/prebuild.status"
BCS_COVERAGE_PREBUILD_LOG="$CASE_ROOT/prebuild.log"
BCS_COVERAGE_PREBUILD_PID=$$
wait_bcs_coverage_prebuild && touch "$CASE_ROOT/server-started"
'''
    status.write_text('23\n')
    result = run_shell(script, tmp_path)
    assert result.returncode != 0
    assert 'cargo failed with diagnostic' in result.stderr
    assert not (tmp_path / 'server-started').exists()


def test_bots_prereqs_defers_absent_bcs_cli_only_while_prebuild_is_live(tmp_path):
    """Cold coverage runs must pass bots_prereqs while prebuild is still compiling."""
    stack_script = tmp_path / 'bcs/scripts/start_bcs_bots.sh'
    stack_script.parent.mkdir(parents=True)
    stack_script.write_text('#!/usr/bin/env bash\nexit 0\n')
    stack_script.chmod(0o755)
    base_script = (
        f'source {shlex.quote(str(ROOT / "singlebox/modules/bcs_coverage.sh"))}\n'
        f'source {shlex.quote(str(ROOT / "singlebox/modules/bots.sh"))}\n'
        + r'''
set -euo pipefail
BCS_DIR="$CASE_ROOT/bcs"
CYAN=""
NC=""
SINGLEBOX_COMMAND=start
bots_dynamic_enabled() { return 1; }
check_openclaw_installed() { return 0; }
check_command() { return 0; }
bcn_plugin_mode() { echo npm; }
bcs_cli_path() { echo "${BCS_CLI_BIN:-$BCS_DIR/target/debug/bcs-cli}"; }
check_bcs_cli_binary() { [ -x "$(bcs_cli_path)" ]; }
singlebox_cmd() { echo "singlebox $*"; }
prereq_ok() { echo "OK:$*"; }
prereq_error() { echo "ERR:$*" >&2; }
prepare_bcs_coverage_bin
bots_prereqs
'''
    )
    # 1. Live in-flight prebuild with absent bcs-cli passes prereqs.
    live_proc = subprocess.Popen(['sleep', '60'])
    try:
        res_live = run_shell(
            base_script,
            tmp_path,
            BCS_COVERAGE_PREBUILD_STATUS=str(tmp_path / 'live.status'),
            BCS_COVERAGE_PREBUILD_PID=str(live_proc.pid),
        )
        assert res_live.returncode == 0, res_live.stdout + res_live.stderr
        assert 'deferred until BCS coverage prebuild completes' in res_live.stdout
    finally:
        live_proc.terminate()
        live_proc.wait()

    # 2. Failed prebuild fails closed in bots_prereqs.
    failed_status = tmp_path / 'failed.status'
    failed_status.write_text('23\n')
    res_failed = run_shell(
        base_script,
        tmp_path,
        BCS_COVERAGE_PREBUILD_STATUS=str(failed_status),
        BCS_COVERAGE_PREBUILD_PID=str(live_proc.pid),
    )
    assert res_failed.returncode == 1, res_failed.stdout + res_failed.stderr
    assert 'bcs-cli not found' in res_failed.stderr

    # 3. Dead prebuild with no status file also fails closed.
    res_dead = run_shell(
        base_script,
        tmp_path,
        BCS_COVERAGE_PREBUILD_STATUS=str(tmp_path / 'missing.status'),
        BCS_COVERAGE_PREBUILD_PID=str(live_proc.pid),
    )
    assert res_dead.returncode == 1, res_dead.stdout + res_dead.stderr
    assert 'bcs-cli not found' in res_dead.stderr


def test_startup_supervisor_preserves_successful_service(tmp_path):
    child = tmp_path / 'service.pid'
    subprocess.run([sys.executable, str(SUPERVISOR), '--keep-success-descendants',
                    str(tmp_path / 'startup.status'), 'bash', '-c',
                    'sleep 60 </dev/null >/dev/null 2>&1 & echo $! > "$1"',
                    'test', str(child)], check=True, timeout=10)
    pid = int(child.read_text())
    try:
        os.kill(pid, 0)
    finally:
        os.kill(pid, signal.SIGKILL)


# Reuse the canonical executable pipeline fixture, including its acceptance and
# report producers; the only substitution here is startup/build behavior.
from test_singlebox_parallel_pipeline import pipeline  # noqa: E402,F401


def pipeline_env(root):
    return {**os.environ, 'PATH': str(root / 'fake-bin') + ':' + os.environ['PATH'],
            'BASH_ENV': str(root / 'fake-bin/bashenv'), 'PYTHON': sys.executable,
            'CASE_ROOT': str(root), 'SINGLEBOX_STUB_LOG': str(root / 'singlebox.log'),
            'UV_STUB_LOG': str(root / 'uv.log')}


def install_startup_fixture(root):
    launcher = root / 'singlebox/singlebox.sh'
    source = launcher.read_text()
    hook = r'''
if [[ "$*" == '--standalone prebuild-bcs-coverage' ]]; then
  test "$BCS_COVERAGE_FORCE_REBUILD" = 1
  echo build >> "$CASE_ROOT/builds"
  sleep 60 &
  build_child=$!
  echo "$build_child" > "$CASE_ROOT/build-child"
  trap 'kill "$build_child" 2>/dev/null || true' EXIT
  touch "$CASE_ROOT/build-started"
  for attempt in {1..500}; do
    [[ -f "$CASE_ROOT/early-services-started" ]] && break
    sleep .02
  done
  test -f "$CASE_ROOT/early-services-started"
  exit "${PREBUILD_RC:-0}"
fi
if [[ "$*" == '--standalone setup all' ]]; then
  for attempt in {1..200}; do
    [[ -f "$CASE_ROOT/build-started" ]] && break
    sleep .02
  done
  test -f "$CASE_ROOT/build-started"
  test "$BCS_SKIP_DEBUG_BUILD" = 1
  touch "$CASE_ROOT/setup-overlapped"
  if [[ "${BLOCK_SETUP:-0}" == 1 ]]; then sleep 60; fi
fi
if [[ "$*" == '--standalone --with-bcs-coverage start all' ]]; then
  test -f "$CASE_ROOT/setup-overlapped"
  test "$BCS_COVERAGE_FORCE_REBUILD" = 0
  touch "$CASE_ROOT/early-services-started"
  for attempt in {1..500}; do
    [[ -f "$BCS_COVERAGE_PREBUILD_STATUS" ]] && break
    sleep .02
  done
  test "$(cat "$BCS_COVERAGE_PREBUILD_STATUS")" = 0 || exit 23
  touch "$CASE_ROOT/bcs-started"
fi
'''
    # Insert before the stub's side effects and existing start-all branch.
    source = source.replace('if [ "$*" = "--standalone setup all" ]',
                            hook + '\nif [ "$*" = "--standalone setup all" ]', 1)
    launcher.write_text(source)


@pytest.mark.parametrize('code', ['0', '23'])
def test_pipeline_prebuild_overlaps_setup_and_early_services(pipeline, code):
    root = pipeline
    install_startup_fixture(root)
    result = subprocess.run(['bash', 'singlebox/ci/singlebox_coverage.sh'], cwd=root,
                            env={**pipeline_env(root), 'PREBUILD_RC': code},
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == int(code), result.stdout + result.stderr
    assert (root / 'setup-overlapped').exists()
    assert (root / 'early-services-started').exists()
    assert (root / 'bcs-started').exists() == (code == '0')
    assert (root / 'builds').read_text().splitlines() == ['build']
    assert_stopped(int((root / 'build-child').read_text()))


def test_pipeline_term_during_setup_reaps_prebuild(pipeline):
    root = pipeline
    install_startup_fixture(root)
    process = subprocess.Popen(['bash', 'singlebox/ci/singlebox_coverage.sh'], cwd=root,
                               env={**pipeline_env(root), 'BLOCK_SETUP': '1'},
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        wait_file(root / 'setup-overlapped', process)
        process.terminate()
        output = process.communicate(timeout=12)
        assert process.returncode == 143, output
        assert_stopped(int((root / 'build-child').read_text()))
        assert not (root / 'bcs-started').exists()
        status = root / 'singlebox/.dependencies/coverage/singlebox/reports/bcs-prebuild.status'
        assert status.read_text().strip() == '143'
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


def test_instrumented_build_keeps_panel_order_flags_and_force_contract(tmp_path):
    script = f'source {ROOT}/singlebox/modules/bcs_coverage.sh\n' + r'''
set -euo pipefail
BCS_DIR="$CASE_ROOT/bcs"
BCS_PANEL_ASSET_DIR="$BCS_DIR/assets/panel"
mkdir -p "$BCS_PANEL_ASSET_DIR/dist"
log_info() { :; }
log_error() { echo "$*" >&2; }
cargo-llvm-cov() { :; }
rustup() { echo llvm-tools-test; }
build_bcs_panel_asset() {
    touch "$BCS_PANEL_ASSET_DIR/dist/index.umd.js"
    echo panel >> "$CASE_ROOT/order"
}
cargo() {
    test "$*" = 'build --workspace --features bcs/a2a-http-e2e'
    test -f "$BCS_PANEL_ASSET_DIR/dist/index.umd.js"
    test "$RUSTFLAGS" = '-Cinstrument-coverage -Clink-dead-code'
    test "$CARGO_PROFILE_DEV_DEBUG" = line-tables-only
    test "$CARGO_INCREMENTAL" = 0
    test "$CARGO_TARGET_DIR" = "$BCS_DIR/target/cov-e2e/llvm-cov-target"
    test "$LLVM_PROFILE_FILE" = "$BCS_DIR/target/tmp/build-%m-%p.profraw"
    echo cargo >> "$CASE_ROOT/order"
    mkdir -p "$CARGO_TARGET_DIR/debug"
    touch "$CARGO_TARGET_DIR/debug/bcs" "$CARGO_TARGET_DIR/debug/bcs-cli"
    chmod +x "$CARGO_TARGET_DIR/debug/"*
}
# Existing binaries cannot bypass the per-run force build.
mkdir -p "$BCS_DIR/target/cov-e2e/llvm-cov-target/debug"
touch "$BCS_DIR/target/cov-e2e/llvm-cov-target/debug/bcs"
chmod +x "$BCS_DIR/target/cov-e2e/llvm-cov-target/debug/bcs"
BCS_COVERAGE_FORCE_REBUILD=1 prepare_bcs_coverage_bin
BCS_COVERAGE_FORCE_REBUILD=0 prepare_bcs_coverage_bin
test "$BCS_BIN" = "$BCS_DIR/target/cov-e2e/llvm-cov-target/debug/bcs"
test "$BCS_CLI_BIN" = "$BCS_DIR/target/cov-e2e/llvm-cov-target/debug/bcs-cli"
test "$LLVM_PROFILE_FILE" = "$BCS_DIR/target/cov-e2e/llvm-cov-target/bcs-%m-%p.profraw"
'''
    result = run_shell(script, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / 'order').read_text().splitlines() == ['panel', 'cargo', 'panel']


def test_detached_bots_term_reaps_pending_workers_and_gateways(tmp_path):
    source = (ROOT / 'apps/bcs/scripts/start_bcs_bots.sh').read_text()
    functions = source[source.index('start_detached_bots_parallel() {'):
                       source.index('# ============================================================================\n# Main')]
    script = functions + r'''
set -euo pipefail
LOG_DIR="$CASE_ROOT"
fail() { :; }
bot_start_specs=(bot1:p:1:s bot2:p:2:s bot3:p:3:s bot4:p:4:s bot5:p:5:s)
start_openclaw() {
    sleep 60 &
    echo $! > "$CASE_ROOT/$1.child"
    while :; do sleep .05; done
}
start_detached_bots_parallel
'''
    process = subprocess.Popen(['bash', '-c', script], cwd=tmp_path,
                               env={**os.environ, 'CASE_ROOT': str(tmp_path)},
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for i in range(1, 6):
            wait_file(tmp_path / f'bot{i}.child', process)
        process.terminate()
        output = process.communicate(timeout=10)
        assert process.returncode == 143, output
        for path in tmp_path.glob('*.child'):
            assert_stopped(int(path.read_text()))
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
