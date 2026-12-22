"""Owned subprocess groups with bounded waits and a credential-free environment."""
import os
import signal
import subprocess
import time


def clean_env():
    return {'PATH': os.defpath, 'LANG': 'en_US.UTF-8', 'LC_ALL': 'en_US.UTF-8',
            'PYTHONDONTWRITEBYTECODE': '1', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1',
            'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
            'GIT_AUTHOR_DATE': '2024-01-01T00:00:00Z',
            'GIT_COMMITTER_DATE': '2024-01-01T00:00:00Z'}


def execute(argv, cwd, timeout=60, env=None):
    started = time.monotonic()
    process = subprocess.Popen([str(x) for x in argv], cwd=cwd,
                               env=clean_env() if env is None else env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, start_new_session=True)
    timed_out = False
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        output, _ = process.communicate(timeout=5)
    except BaseException:
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=5)
        raise
    return {'returncode': process.returncode, 'timed_out': timed_out,
            'seconds': time.monotonic() - started, 'output': output}


def git(project, *arguments):
    result = execute(['git', '-c', 'core.hooksPath=' + os.devnull, *arguments], project)
    if result['returncode'] or result['timed_out']:
        raise ValueError('Git operation failed: ' + result['output'][-1500:])
    return result['output']


def init_git(project):
    git(project, 'init', '--quiet')
    git(project, 'add', '--all')
    git(project, '-c', 'user.name=BCN Bench', '-c', 'user.email=bench@example.invalid',
        'commit', '--quiet', '-m', 'Pinned upstream baseline')
    return git(project, 'rev-parse', 'HEAD').strip()
