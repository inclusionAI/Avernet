"""Launch existing dual runners without sourcing account scripts or sharing state."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import signal
import subprocess
import sys
from functools import lru_cache

from .bindings import require
from .results import summarize_run

ROOT = Path(__file__).resolve().parents[1]
CLI = Path.home() / '.local/bin/bcs-cli'
SERVER = ROOT.parents[1] / 'target/debug/bcs'


@lru_cache(maxsize=2)
def digest(path):
    require(path.is_file() and os.access(path, os.X_OK), 'artifact')
    hasher = hashlib.sha256()
    with path.open('rb') as fp:
        for chunk in iter(lambda: fp.read(1048576), b''):
            hasher.update(chunk)
    return hasher.hexdigest()


def child_env(values):
    env = {key: value for key, value in os.environ.items() if key in {
        'PATH', 'HOME', 'LANG', 'TZ', 'LC_ALL', 'SSL_CERT_FILE', 'SSL_CERT_DIR',
        'HTTPS_PROXY', 'NO_PROXY', 'https_proxy', 'no_proxy', 'TMPDIR'}}
    return {**env, **values}


def arguments(spec, snapshot, state, run_id):
    argv = [spec.cmd, '--profile', str(snapshot / spec.profile), *spec.extra]
    for opt, name in [('--station-profile', spec.station), ('--templates-profile', spec.templates)]:
        if name:
            argv.extend([opt, str(snapshot / name)])
    if spec.cli:
        argv.extend(['--cli-binary', str(CLI)])
        if spec.cmd != 'dual-nested-fixed-loop-run':
            argv.extend(['--cli-binary-sha256', digest(CLI)])
    if spec.binary:
        argv.extend(['--binary', str(SERVER), '--binary-sha256', digest(SERVER)])
    if spec.cmd in {'dual-slow-judge-run', 'dual-provider-owner-run', 'dual-session-owner-run'}:
        argv.extend(['--leaf-root', str(state.parent.parent / 'leaves' / state.name)])
    require(not spec.receiver, 'external_receiver_and_signing_key')
    return argv + ['--state-dir', str(state), '--run-id', run_id, '--confirm-run-id', run_id, '--allow-write']


def execute(spec, snapshot, state, run_id, values):
    require(not state.exists(), 'state_exists')
    argv = arguments(spec, snapshot, state, run_id)
    proc = subprocess.Popen([sys.executable, '-B', 'runner.py', *argv], cwd=ROOT,
                            env=child_env(values), start_new_session=True, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors='replace')
    try:
        out, err = proc.communicate(timeout=1000 if spec.cmd == 'dual-draft-delivery-run' else 240)
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
        except ProcessLookupError:
            proc.wait()
        if isinstance(error, KeyboardInterrupt):
            raise
        return {'status': 'ERROR', 'category': 'timeout', 'effects_cleanup': 'unconfirmed'}
    return summarize_run(state, proc.returncode, out, err)
