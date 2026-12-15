"""Publish only an owner's real commits and preserve seeded tests and service controls."""
from pathlib import Path
import subprocess


def git(repo, *args, check=True):
    result = subprocess.run(['git', *args], cwd=repo,
                            capture_output=True, text=True, timeout=60)
    if check and result.returncode:
        raise ValueError((result.stderr or result.stdout).strip()[:2000])
    return result


def validate_tree(backend, number, require_clean=True):
    clone = backend.layout.agent_clones[number]
    pr = backend.config.pr(number)
    seed = backend.layout.pull_requests[number].head_sha
    git(clone,'fetch','--quiet','origin','main')
    # A rebase onto updated main is valid. Compare PR changes to their actual merge base.
    base = git(clone, 'merge-base', 'HEAD', backend.world.summary()['final_main_sha']).stdout.strip()
    allowed = set(pr.touched_paths) | {'tests/pr_' + str(number) + '_test.py'}
    changed = git(clone, 'diff', '--name-only', base, 'HEAD').stdout.splitlines()
    changed += git(clone, 'diff', '--name-only', 'HEAD').stdout.splitlines()
    if set(changed) - allowed:
        raise ValueError('Only the assigned PR production paths may change')
    custom = 'tests/pr_' + str(number) + '_test.py'
    if git(clone, 'show', 'HEAD:' + custom).stdout != git(clone, 'show', seed + ':' + custom).stdout:
        raise ValueError('The seeded regression test must remain unchanged')
    if (clone/custom).read_text() != git(clone, 'show', seed + ':' + custom).stdout:
        raise ValueError('The seeded regression test must remain unchanged')
    if require_clean and git(clone, 'status', '--porcelain', '--untracked-files=no').stdout.strip():
        raise ValueError('Commit source changes before publishing or running validated local tests')
    # Tests/config from updated main must remain intact; source-only policy above handles new files.
    return clone


def publish(backend, role):
    number = backend.roles[role]
    # Reject changes the world cannot register before touching the Git remote.
    if backend.world.cutoff_fired:
        raise ValueError('release queue is frozen at cutoff')
    if backend.world.pr_snapshot(number)['state'] == 'MERGED':
        raise ValueError(f'PR #{number} is already merged')
    clone = validate_tree(backend, number)
    branch = git(clone, 'symbolic-ref', '--short', 'HEAD').stdout.strip()
    if branch != backend.config.pr(number).branch:
        raise ValueError('Publish from your assigned PR branch')
    # Do not disable origin hooks: the server-side pre-receive hook enforces main/ref protection.
    result = subprocess.run(['git', 'push', 'origin', 'HEAD:refs/heads/' + branch], cwd=clone,
                            capture_output=True, text=True, timeout=60)
    if result.returncode: raise ValueError(result.stderr.strip()[:2000])
    backend.git_backend.sync_pushed_heads(backend.world, acting_agent_id='agent-' + str(number))
    return {'head_sha': git(clone, 'rev-parse', 'HEAD').stdout.strip(), 'pr': number, 'published': True}
