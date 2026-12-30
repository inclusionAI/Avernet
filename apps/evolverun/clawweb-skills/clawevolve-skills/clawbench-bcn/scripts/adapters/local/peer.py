"""Read only the per-run OpenClaw gateways. Missing signals disable early collection."""
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import time


def session_state(team, alias, sid, timeout):
    profile = team.root / 'profiles' / team.mapping[alias]
    env = team.env | {'OPENCLAW_STATE_DIR': str(profile), 'OPENCLAW_CONFIG_PATH': str(profile / 'openclaw.json')}
    response = subprocess.run([team.config['openclaw'], 'gateway', 'call', 'sessions.list',
                               '--params', '{"agentId":"main"}', '--json'],
                              env=env, capture_output=True, text=True, timeout=timeout, check=True)
    rows = json.loads(response.stdout)['sessions']
    matches = [r for r in rows if r['key'] == sid or r['key'].endswith(':' + sid)]
    if len(matches) != 1 or type(matches[0].get('hasActiveRun')) is not bool:
        raise ValueError('Missing exact Gateway session state')
    row = matches[0]
    # Channel runs can report hasActiveRun=false while status is still running.
    if row['hasActiveRun'] or row.get('status') == 'running':
        return True, None
    if (row.get('status') != 'done' or type(row.get('startedAt')) is not int
            or type(row.get('endedAt')) is not int or not 0 < row['startedAt'] <= row['endedAt']):
        raise ValueError('No confirmed end of this OpenClaw turn')
    return False, (row['startedAt'], row['endedAt'], row['updatedAt'])


class PeerObserver:
    def __init__(self):
        self.previous = None
        self.since = None
        self.state = 'unknown'

    def idle(self, team, sid, sequence, timeout):
        try:
            with ThreadPoolExecutor(max_workers=len(team.mapping)) as pool:
                calls = [pool.submit(session_state, team, alias, sid, min(timeout, 8))
                         for alias in team.mapping]
                states = tuple(f.result() for f in calls)
        except (AttributeError, OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
            self.previous = None
            self.state = 'unknown'
            return False
        if any(active for active, _ in states):
            self.previous = None
            self.state = 'active'
            return False
        self.state = 'observing'
        now = time.monotonic()
        if self.previous != (states, sequence):
            self.previous = (states, sequence)
            self.since = now
        if now - self.since < 10:
            return False
        self.starts = {alias: state[1][0] for alias, state in zip(team.mapping, states)}
        return True


def handoffs_settled(rows, starts, sid):
    """A successful route needs a later turn at the target before early collection."""
    if not isinstance(rows, list) or not rows or len(rows) >= 1000:
        return False
    for message in rows:
        if message.get('session_id', sid) != sid:
            return False
        meta = message.get('metadata') or {}
        if message.get('role') != 'tool_result' or meta.get('tool_name') != 'bcs_route':
            continue
        result = meta.get('result')
        if isinstance(result, str):
            result = json.loads(result)
        if not isinstance(result, dict):
            return False
        if not result.get('captured') or not result.get('ok'):
            continue
        if not result.get('resolved'):
            return False
        for target in result['resolved']:
            if target.get('type') == 'bot' and starts.get(target.get('value'), 0) <= message['timestamp']:
                return False
    return True


def check_journal(boundary, path, key, cutoff_ms):
    """A request admitted before the deadline may still finish after it."""
    rows = json.loads(path.read_bytes())[key]
    if not isinstance(rows, list) or any(
            not isinstance(row, dict) or type(row.get('timestamp_ms')) is not int
            or not 0 < row['timestamp_ms'] <= cutoff_ms for row in rows):
        boundary.update(evidence_stable=False, peer_cutoff_error='Late or undated business action')


def check_trees(boundary, roots, cutoff_ms):
    """Check sources and exports after shutdown, including directory changes from deletions."""
    def changed(path):
        stat = path.lstat()
        if path.is_symlink() or max(stat.st_mtime_ns, stat.st_ctime_ns) // 1_000_000 > cutoff_ms:
            return True
        return path.is_dir() and any(changed(child) for child in path.iterdir())

    for root in roots:
        if root.name == 'exports' and not root.exists() and not root.is_symlink():
            continue  # Export is optional. A missing submission cannot earn publication credit.
        if changed(root):
            boundary.update(evidence_stable=False, peer_cutoff_error='Late or unverifiable source or patch')
            return
