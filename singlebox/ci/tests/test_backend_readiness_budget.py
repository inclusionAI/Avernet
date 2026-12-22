"""Exercise Backend readiness budgets without starting services or waiting."""
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[3]


def run_shell(source, **overrides):
    env = os.environ.copy()
    for name in ('BACKEND_READY_ATTEMPTS', 'SINGLEBOX_COVERAGE', 'BASH_ENV'):
        env.pop(name, None)
    return subprocess.run(
        ['bash', '-c', source], env={**env, **overrides},
        text=True, capture_output=True, timeout=5, check=True,
    ).stdout.strip()


@pytest.mark.parametrize('coverage,override,attempts', [
    ('0', None, 120), ('1', None, 240), ('1', '', 240),
    ('0', '7', 7), ('1', '7', 7),
])
def test_backend_wait_budget(coverage, override, attempts):
    env = {'SINGLEBOX_COVERAGE': coverage}
    if override is not None:
        env['BACKEND_READY_ATTEMPTS'] = override
    source = f'source "{ROOT}/singlebox/modules/backend.sh"\n' + r'''
checks=0 sleeps=0 stopped=0
backend_ready() { checks=$((checks + 1)); return 1; }
sleep() { [ "$1" = 0.5 ] || exit 90; sleeps=$((sleeps + 1)); }
backend_stop() { stopped=$((stopped + 1)); }
log_error() { :; }
backend_wait_until_ready "$$"
rc=$?
printf '%s %s %s %s\n' "$rc" "$checks" "$sleeps" "$stopped"
'''
    assert run_shell(source, **env) == f'1 {attempts} {attempts} 1'


@pytest.mark.parametrize('exited,expected', [('0', '0 1 0 0'), ('1', '1 0 0 1')])
def test_backend_returns_immediately_when_ready_or_exited(exited, expected):
    source = f'source "{ROOT}/singlebox/modules/backend.sh"\n' + r'''
checks=0 sleeps=0 stopped=0
kill() { [ "$1" = -0 ] || exit 91; [ "$EXITED" = 0 ]; }
backend_ready() { checks=$((checks + 1)); return 0; }
sleep() { sleeps=$((sleeps + 1)); }
backend_stop() { stopped=$((stopped + 1)); }
log_error() { :; }
backend_wait_until_ready "$$"
rc=$?
printf '%s %s %s %s\n' "$rc" "$checks" "$sleeps" "$stopped"
'''
    assert run_shell(source, SINGLEBOX_COVERAGE='1', EXITED=exited) == expected


@pytest.mark.parametrize('override,expected', [(None, '240'), ('', '240'), ('7', '7')])
def test_coverage_launcher_passes_budget_to_stack(override, expected):
    source = (ROOT / 'singlebox/ci/singlebox_coverage.sh').read_text()
    start = source.index('  launch_coverage_stack() {')
    end = source.index('\n  timed_phase "stack_start"', start)
    # Execute the production launcher, replacing only its process boundary.
    script = source[start:end] + r'''
run_startup_command() {
    for arg in "$@"; do
        case "$arg" in BACKEND_READY_ATTEMPTS=*) printf '%s\n' "${arg#*=}";; esac
    done
}
launch_coverage_stack start all
'''
    env = {} if override is None else {'BACKEND_READY_ATTEMPTS': override}
    assert run_shell(script, **env) == expected
