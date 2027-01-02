"""Execute the real BCS runner against isolated command fixtures."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def phase_repo(tmp_path):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    scripts = tmp_path / 'apps/bcs/scripts'
    (scripts / 'e2e-test').mkdir(parents=True)
    shutil.copy(ROOT / 'apps/bcs/scripts/e2e_coverage.sh', scripts)
    shutil.copy(ROOT / 'apps/bcs/scripts/local_principal_env.sh', scripts)
    (scripts / 'e2e-test/mock_services.sh').write_text('bcs_e2e_mock_stop() { :; }\n')
    tools = tmp_path / 'bin'
    tools.mkdir()
    events = tmp_path / 'events'
    for file, text in {
        'e2e-test/e2e.sh': 'echo stories >> "$EVENTS"; echo hit >> "$BCS_LOG"; exit "${STORIES_RC:-0}"',
        'caller_e2e_coverage.sh': 'echo caller >> "$EVENTS"; exit "${CALLER_RC:-0}"',
        'oauth_e2e_coverage.sh': 'echo oauth >> "$EVENTS"; exit "${OAUTH_RC:-0}"',
        'cell_e2e_coverage.sh': 'echo cell >> "$EVENTS"; exit "${CELL_RC:-0}"',
        'db_contract_e2e_coverage.sh': 'echo db_contract >> "$EVENTS"; exit "${DB_CONTRACT_RC:-0}"',
    }.items():
        (scripts / file).write_text(text + '\n')
    for file in ('e2e_cov_gate.py', 'adapters_endpoint_coverage.py', 'cli_command_coverage.py'):
        (scripts / file).write_text(
            'import os,sys\nfrom pathlib import Path\n'
            'with Path(os.environ["EVENTS"]).open("a") as f: f.write(Path(__file__).name+"\\n")\n'
            'assert "hit" in Path(os.environ["BCS_LOG"]).read_text()\n'
            'sys.exit(int(os.environ.get("GATE_RC", "0")))\n'
        )
    singlebox = tmp_path / 'singlebox'
    singlebox.mkdir()
    (singlebox / 'singlebox.sh').write_text('#!/bin/bash\necho stop >> "$EVENTS"\n')
    (singlebox / 'singlebox.sh').chmod(0o755)
    cov = tmp_path / 'apps/bcs/target/cov-e2e'
    (cov / 'llvm-cov-target/debug').mkdir(parents=True)
    cli = cov / 'llvm-cov-target/debug/bcs-cli'
    cli.write_text('#!/bin/sh\nexit 0\n')
    cli.chmod(0o755)
    for file, text in {
        'lsof': 'exit 1',
        'cargo': 'echo report >> "$EVENTS"; test -f "$PROFILE" || exit 22; echo TOTAL',
    }.items():
        (tools / file).write_text('#!/bin/sh\n' + text + '\n')
        (tools / file).chmod(0o755)
    profile = cov / 'llvm-cov-target/bcs-current.profraw'
    profile.write_text('current')
    (cov / 'cli_commands.log').write_text('cli-hit\n')
    bcs_log = tmp_path / 'bcs.log'
    bcs_log.write_text('previous-hit\n')
    env = {**os.environ, 'PATH': str(tools) + ':' + os.environ['PATH'],
           'EVENTS': str(events), 'BCS_LOG': str(bcs_log), 'PROFILE': str(profile)}
    for key in ('BCS_E2E_MOCK_BASE_URL', 'BCS_E2E_CHANGED_BASE_REF', 'BCS_E2E_CHANGED_LINE_MIN',
                'AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE',
                'BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY'):
        env.pop(key, None)
    return tmp_path, env, events, profile


def run(repo, *args, **overrides):
    path, env, events, profile = repo
    result = subprocess.run(['bash', 'apps/bcs/scripts/e2e_coverage.sh', *args],
                            cwd=path, env={**env, **overrides}, capture_output=True, text=True)
    lines = events.read_text().splitlines() if events.exists() else []
    return result, lines


def test_shared_phase_keeps_server_and_profiles_for_later_report(phase_repo):
    result, events = run(phase_repo, '--skip-start', '--shared-tests-only', STORIES_RC='7')
    assert result.returncode == 7, result.stderr
    assert events == ['stories']
    assert phase_repo[3].exists()


def test_aggregate_phase_preserves_evidence_runs_all_gates_and_cleans_profiles(phase_repo):
    result, events = run(phase_repo, '--skip-start', '--aggregate-only', GATE_RC='9')
    assert result.returncode == 9, result.stderr
    assert not {'stories', 'caller', 'oauth', 'cell', 'db_contract'}.intersection(events)
    assert events.count('report') == 3
    assert 'e2e_cov_gate.py' in events and 'adapters_endpoint_coverage.py' in events
    assert 'cli_command_coverage.py' in events
    assert not phase_repo[3].exists()
    assert (phase_repo[0] / 'bcs.log').read_text() == 'previous-hit\n'


def test_aggregate_phase_fails_closed_when_all_reports_cannot_merge(phase_repo):
    path, _, events, profile = phase_repo
    missing_profile = path / 'apps/bcs/target/cov-e2e/llvm-cov-target/missing.profraw'
    result, lines = run(
        phase_repo, '--skip-start', '--aggregate-only', PROFILE=str(missing_profile)
    )
    assert result.returncode == 1, result.stderr
    assert lines.count('report') == 1
    assert profile.exists() is False
    assert 'FAIL: BCS LLVM coverage aggregation failed' in result.stderr
    summary = path / 'apps/bcs/target/cov-e2e/summary.json'
    assert summary.exists() is False


@pytest.mark.parametrize('failing_producer', ['CALLER_RC', 'CELL_RC', 'DB_CONTRACT_RC'])
def test_default_still_runs_all_tests_and_reports_after_failure(phase_repo, failing_producer):
    result, events = run(phase_repo, '--skip-start', **{failing_producer: '8'})
    assert result.returncode == 8, result.stderr
    assert events[:5] == ['stories', 'caller', 'oauth', 'cell', 'db_contract']
    assert events.count('report') == 3


@pytest.mark.parametrize('args', [
    ['--shared-tests-only'], ['--aggregate-only'],
    ['--skip-start', '--shared-tests-only', '--aggregate-only'],
    ['--skip-start', '--aggregate-only', '--no-stop'],
])
def test_rejects_unsafe_phase_combinations_before_touching_services(phase_repo, args):
    result, events = run(phase_repo, *args)
    assert result.returncode == 2
    assert events == []


def test_conflicting_principal_aliases_fail_before_any_story_runs(phase_repo):
    result, events = run(
        phase_repo, '--skip-start', '--shared-tests-only',
        AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE='left-test-key',
        BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY='right-test-key',
    )
    assert result.returncode == 1
    assert events == []
    assert 'local Principal signing keys must match' in result.stderr


@pytest.mark.parametrize('failure', ['', 'merge', 'json', 'interrupt'])
def test_merge_once_reuses_fresh_profdata_for_concurrent_reports_and_cleans(phase_repo, failure):
    """The two readers must rendezvous without any discoverable raw profile."""
    import sys

    path, _, _, profile = phase_repo
    cov = profile.parents[1]
    quarantine = cov.with_name(cov.name + '.profraw-merged-quarantine')
    quarantine.mkdir()
    (quarantine / 'stale.profraw').write_text('stale')
    legacy_quarantine = cov / '.profraw-merged-quarantine'
    legacy_quarantine.mkdir()
    (legacy_quarantine / 'stale.profraw').write_text('stale')
    for folder in (cov, cov / 'llvm-cov-target'):
        (folder / 'stale.profdata').write_text('old')
    # Preserve colliding producer filenames while moving profiles.
    duplicate = cov / 'other/bcs-current.profraw'
    duplicate.parent.mkdir()
    duplicate.write_text('other')
    cargo = path / 'bin/cargo'
    cargo.write_text(f'#!{sys.executable}\n' + '''import os, signal, sys, time
from pathlib import Path
cov = Path(os.environ['CARGO_TARGET_DIR'])
quarantine = cov.with_name(cov.name + '.profraw-merged-quarantine')
args = sys.argv[1:]
kind = 'cobertura' if '--cobertura' in args else ('json' if '--json' in args else 'text')
with Path(os.environ['EVENTS']).open('a') as f:
    f.write(kind + '\\n')
assert args[args.index('--failure-mode') + 1] == 'all'
assert '--ignore-filename-regex' in args
if kind == 'cobertura':
    assert not list(cov.rglob('*.profdata')), 'stale profdata was not removed'
    assert not quarantine.exists()
    assert not (cov / '.profraw-merged-quarantine').exists()
    assert len(list(cov.rglob('*.profraw'))) == 2
    if os.environ.get('REPORT_FAILURE') == 'merge':
        sys.exit(17)
    (cov / 'llvm-cov-target/current.profdata').write_text('fresh')
    Path(args[args.index('--output-path') + 1]).write_text('<coverage/>')
else:
    assert not list(cov.rglob('*.profraw')), 'reader attempted another merge'
    assert (cov / 'llvm-cov-target/current.profdata').read_text() == 'fresh'
    assert len(list(quarantine.rglob('*.profraw'))) == 2
    (cov / (kind + '.started')).touch()
    peer = cov / ('text.started' if kind == 'json' else 'json.started')
    deadline = time.monotonic() + 5
    while not peer.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert peer.exists(), 'reports were run serially'
    if kind == 'json' and os.environ.get('REPORT_FAILURE') == 'interrupt':
        # Interrupt the runner while its quarantine is populated.
        os.kill(int(os.environ['RUNNER_PID']), signal.SIGTERM)
    if kind == 'json' and os.environ.get('REPORT_FAILURE') == 'json':
        sys.exit(19)
    print('{}' if kind == 'json' else 'TOTAL')
''')
    # Expose the runner PID to the fixture without changing production behavior.
    runner = path / 'apps/bcs/scripts/e2e_coverage.sh'
    runner.write_text(runner.read_text().replace('set -euo pipefail', 'set -euo pipefail\nexport RUNNER_PID=$$', 1))
    result, events = run(phase_repo, '--skip-start', '--aggregate-only', REPORT_FAILURE=failure)
    assert not quarantine.exists()
    assert not legacy_quarantine.exists()
    assert not list(cov.rglob('*.profraw'))
    if failure == 'merge':
        assert result.returncode == 1, result.stdout + result.stderr
        assert not {'text', 'json', 'e2e_cov_gate.py'}.intersection(events)
        assert not (cov / 'summary.json').exists()
        assert not (cov / 'coverage.txt').exists()
    elif failure == 'interrupt':
        assert result.returncode == 143, result.stdout + result.stderr
    else:
        assert result.returncode == (1 if failure else 0), result.stdout + result.stderr
        assert events[0:2] == ['stop', 'cobertura']
        assert set(events[2:4]) == {'text', 'json'}
        assert (cov / 'cobertura.xml').read_text() == '<coverage/>'
        assert (cov / 'coverage.txt').read_text().strip() == 'TOTAL'
        assert (cov / 'summary.json').exists() is (not failure)
        for phase in ('bcs_stop', 'bots_bcsfuse_stop', 'llvm_cobertura_merge',
                      'llvm_text_json_parallel', 'e2e_cov_gate', 'endpoint_coverage',
                      'cli_command_coverage'):
            assert f'[bcs-timing] {phase}=' in result.stdout


def test_db_contract_companion_wiring_matches_the_coverage_runner():
    """The db-contract companion (the e2e-unreachable lock-wait contract suites)
    must run in the parallel companion phase self-driven — no --run-only, it
    owns its own cargo-test build+run — and the standalone coverage runner
    must invoke the same script, so both entry paths exercise it."""
    sys.path.insert(0, str(ROOT / 'apps/bcs/scripts/ci'))
    try:
        import companion_coverage
        assert 'db_contract' in companion_coverage.SELF_DRIVEN_COMPANIONS
        assert 'db_contract' not in companion_coverage.RUN_ONLY_COMPANIONS
        # The shared stack companions keep their --run-only contract.
        assert set(companion_coverage.RUN_ONLY_COMPANIONS) == {'caller', 'oauth'}
        runner = (ROOT / 'apps/bcs/scripts/e2e_coverage.sh').read_text()
        assert 'scripts/db_contract_e2e_coverage.sh' in runner, (
            'the standalone coverage runner must invoke the db-contract companion')
    finally:
        sys.path.remove(str(ROOT / 'apps/bcs/scripts/ci'))
