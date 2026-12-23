"""Run the unfiltered BCS E2E suite twice on a disposable local Singlebox.

Start the Provider/Judge mock, then run `singlebox.sh --standalone setup bots`
and `singlebox.sh --standalone start bcs_bots`
in an isolated checkout first. Export the same STANDALONE_OPENCLAW_ROOT,
STANDALONE_RUNTIME_DIR, BCS_E2E_MOCK_BASE_URL, BCS_BIN and BCS_CLI_BIN.
Run `python3 singlebox/verity/test_bot_lifecycle_live.py --disposable`.
The suite mutates groups. The caller owns startup and final stack teardown.
"""

import argparse
from collections import Counter
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[2]
ROLES = {
    'ceo': 'CEO', 'product-manager': '产品经理', 'engineering': '研发',
    'verification': '验证', 'customer-service': '客服',
}
REQUIRED = {
    'test_register_full_flow': 1,
    'test_ep_private_bot_rejects_friend_request': 2,
    'story_user_prepares_agent_network': 1,
    'story_operator_coordinates_with_cli': 1,
    'story_cli_operator_creates_custom_collaboration': 1,
    'story_cli_operator_diagnoses_service_and_registration_in_terminal': 2,
    'story_authority_user_journey': 2,
}
EVENT = re.compile(r'(removed )?ephemeral Bot case=(\w+) uuid='
                   r'(bot_[0-9a-f]{8}|e2e-(?:requester|private)-[0-9a-f]{32})( \(GET 404\))?$')


def request(port, method, path, expected=200, body=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
    try:
        conn.request(method, path, body=body, headers={
            'Content-Type': 'application/json',
            'X-Mock-User-Id': os.getenv('BCS_MOCK_USER_ID', '001'),
        })
        response = conn.getresponse()
        if response.status != expected:
            raise AssertionError(f'{method} {path}: expected {expected}, got {response.status}')
        if expected == 200:
            return json.load(response)
    finally:
        conn.close()


def residents(profiles, port):
    ids = {}
    for role, name in ROLES.items():
        session = json.loads((profiles / role / '.bcs/session.json').read_bytes())
        uuid = session['bot_uuid']
        if not re.fullmatch(r'bot_[0-9a-f]{8}', uuid) or uuid in ids.values():
            raise AssertionError(f'Invalid or duplicate identity for {role}')
        bot = request(port, 'GET', '/bots/' + uuid)
        if bot['bot_uuid'] != uuid or bot['capabilities']['name'] != name:
            raise AssertionError(f'Unexpected remote identity for {role}')
        ids[role] = uuid
    return ids


def gateways():
    path = Path(os.environ['STANDALONE_RUNTIME_DIR']) / 'bcs_bot_ports.env'
    ports = dict(re.findall(r'^BOT([1-5])_PORT=(\d+)$', path.read_text(), re.MULTILINE))
    if len(ports) != 5 or len(set(ports.values())) != 5:
        raise AssertionError('Expected five distinct OpenClaw gateway ports')
    return [int(port) for port in ports.values()]


def check_gateways(ports, running):
    for port in ports:
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        try:
            conn.connect()
            if not running:
                raise AssertionError(f'Gateway still listening on {port} after stop')
            conn.request('GET', '/health')
            if conn.getresponse().status != 200:
                raise AssertionError(f'Unhealthy gateway on {port}')
        except ConnectionRefusedError:
            if running:
                raise
        finally:
            conn.close()


def singlebox(*args, env=None, check=True):
    merged = os.environ.copy()
    if env:
        merged.update(env)
    result = subprocess.run(
        ['bash', 'singlebox/singlebox.sh', '--standalone', *args], cwd=ROOT, env=merged,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
    if check and result.returncode != 0:
        raise AssertionError(f'singlebox {args} failed rc={result.returncode}: {result.stdout[-2000:]}')
    return result


def free_ports(count):
    sockets, ports = [], []
    try:
        for _ in range(count):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(('127.0.0.1', 0))
            sockets.append(sock)
            ports.append(sock.getsockname()[1])
    finally:
        for sock in sockets:
            sock.close()
    ports = sorted(set(ports))
    if len(ports) != count:
        raise AssertionError('Could not allocate distinct free loopback ports')
    return ports


def process_alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        return Path(f'/proc/{pid}/stat').read_text().split()[2] != 'Z'
    except OSError:
        return True


def write_dynamic_manifest(directory, profiles, displays, ports):
    directory.mkdir(parents=True, exist_ok=True)
    bots = []
    for profile, display in zip(profiles, displays):
        source = directory / profile
        source.mkdir(exist_ok=True)
        for name in ('AGENTS.md', 'IDENTITY.md', 'KNOWLEDGE.md'):
            (source / name).write_text(f'# {display}\n')
        bots.append({
            'profile': profile, 'name': display, 'summary': f'{display} live e2e',
            'domains': 'utility', 'skills': 'reply', 'source': profile,
            'runtime': {'type': 'openclaw'}, 'lifecycle': 'resident',
        })
    manifest = {
        'version': 2, 'name': 'dynamic-live-e2e', 'port_start': ports[0],
        'port_step': ports[1] - ports[0] if len(ports) > 1 else 1, 'bots': bots,
    }
    (directory / 'bots.json').write_text(json.dumps(manifest))
    return manifest


def cleanup_dynamic(manifest_dir, profile_names, *, env=None, root=None):
    """Remove only resources whose purge was confirmed by BCS.

    Any failure is raised after preserving the affected profile directories,
    manifest and first-start progress, so a later retry can still finish.
    """
    errors = []
    result = singlebox('stop', 'bots', '--profile-dir', str(manifest_dir), env=env, check=False)
    if result.returncode != 0:
        errors.append(f'stop bots failed rc={result.returncode}: {(result.stdout or "")[-500:]}')
    root = Path(root or os.environ['STANDALONE_OPENCLAW_ROOT'])
    confirmed = []
    for profile in profile_names:
        result = singlebox('purge', 'bots', '--profile-dir', str(manifest_dir),
                           '--bot-profile', profile, '--allow-resident', env=env, check=False)
        if result.returncode != 0:
            errors.append(f'purge {profile} failed rc={result.returncode}: {(result.stdout or "")[-500:]}')
            continue
        confirmed.append(profile)
    for profile in confirmed:
        shutil.rmtree(root / 'profiles' / profile, ignore_errors=True)
        shutil.rmtree(root / 'workspaces' / profile, ignore_errors=True)
    if not errors:
        for path in (root / 'profiles').glob('.singlebox-bootstrap-*.json'):
            try:
                state = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if state.get('dir') == str(manifest_dir.resolve()):
                path.unlink()
    if errors:
        raise AssertionError('Dynamic cleanup failed: ' + '; '.join(errors))


def group_message_ids(port, group_id, session_id=None):
    session_ids = [session_id] if session_id else []
    if not session_ids:
        payload = request(port, 'GET', f'/groups/{group_id}/sessions?limit=50')
        items = payload.get('items', []) if isinstance(payload, dict) else payload
        session_ids = [item.get('session_id') or item.get('id') for item in items]
    ids = set()
    for sid in session_ids:
        if not sid:
            continue
        rows = request(port, 'GET', f'/sessions/{sid}/messages?limit=100')
        if isinstance(rows, dict):
            rows = rows.get('messages') or rows.get('items') or []
        for row in rows:
            if isinstance(row, dict) and row.get('id'):
                ids.add(row['id'])
    return ids


def check_default_port_mismatch(profiles, port, before, gid):
    ports_file = Path(os.environ['STANDALONE_RUNTIME_DIR']) / 'bcs_bot_ports.env'
    original_ports = ports_file.read_bytes()
    old_ports = gateways()
    session_files = [profiles / role / '.bcs/session.json' for role in ROLES]
    original_sessions = {path: path.read_bytes() for path in session_files}
    database = Path(os.environ['STANDALONE_RUNTIME_DIR']) / 'bcs_data' / 'bcs.db'
    try:
        singlebox('setup', 'bots', env={'BCS_BOT_PORT_AUTO': '1'})
        new_ports = gateways()
        if new_ports == old_ports:
            raise AssertionError('Auto port assignment did not change the default port record')
        result = singlebox('clean', 'bcs_bots', check=False)
        if result.returncode == 0:
            raise AssertionError('Joint reset succeeded while saved default gateway ports differed')
        if not database.is_file():
            raise AssertionError('Refused default reset removed the SQLite database')
        check_gateways(old_ports, True)
        if {path: path.read_bytes() for path in session_files} != original_sessions:
            raise AssertionError('Refused default reset changed resident session files')
        if residents(profiles, port) != before:
            raise AssertionError('Refused default reset changed resident identities')
        if request(port, 'GET', '/groups/' + gid)['id'] != gid:
            raise AssertionError('Refused default reset changed the pre-existing group')
        print('F14: refused default clean on gateway port mismatch; sessions, DB and BCS preserved', flush=True)
    finally:
        ports_file.write_bytes(original_ports)
        check_gateways(old_ports, True)


def check_dynamic_rule_switch_reset(port):
    suffix = os.urandom(3).hex()
    profile = f'e2e-dyn-rule-{suffix}'
    display = f'{profile}-bot'
    manifest_dir = Path(tempfile.mkdtemp(prefix='e2e-dyn-f15-'))
    isolated_root = Path(tempfile.mkdtemp(prefix='e2e-dyn-f15-root-'))
    env = {'STANDALONE_OPENCLAW_ROOT': str(isolated_root)}
    gw_port = free_ports(1)[0]
    write_dynamic_manifest(manifest_dir, [profile], [display], [gw_port])
    original_manifest = (manifest_dir / 'bots.json').read_text()
    profile_root = isolated_root / 'profiles'
    session = profile_root / profile / '.bcs/session.json'
    database = Path(os.environ['STANDALONE_RUNTIME_DIR']) / 'bcs_data' / 'bcs.db'
    group_id = None
    session_id = None
    uuid = None
    try:
        singlebox('start', 'bots', '--profile-dir', str(manifest_dir), env=env)
        if not session.is_file():
            raise AssertionError('Dynamic OpenClaw bot did not register a session')
        original_session = session.read_bytes()
        uuid = json.loads(original_session)['bot_uuid']
        if request(port, 'GET', '/bots/' + uuid)['bot_uuid'] != uuid:
            raise AssertionError('Dynamic bot identity is not readable before reset')
        created = request(port, 'POST', '/groups', body=json.dumps({'driver_bot': uuid}))
        group_id = created['id']
        session_id = created.get('session_id')
        message = request(port, 'POST', f'/groups/{group_id}/messages', body=json.dumps({
            'sender': uuid, 'content': 'F15 preserved message', 'message_type': 'bot', 'role': 'user'}))
        if not message.get('message_id'):
            raise AssertionError('Dynamic bot group message was not accepted')
        if message['message_id'] not in group_message_ids(port, group_id, session_id):
            raise AssertionError('Dynamic bot group message is not readable before reset')
        manifest = json.loads(original_manifest)
        manifest['bots'][0].pop('source', None)
        manifest['bots'][0]['runtime'] = {'type': 'rule', 'behavior': {'type': 'echo', 'repeat': 1}}
        (manifest_dir / 'bots.json').write_text(json.dumps(manifest))
        result = singlebox('clean', 'bcs_bots', '--profile-dir', str(manifest_dir),
                           env=env, check=False)
        if result.returncode == 0:
            raise AssertionError('Joint reset succeeded for rule profile with stale openclaw.json')
        if 'still has an OpenClaw configuration' not in result.stdout:
            raise AssertionError(
                'Dynamic reset was refused for an unrelated reason: ' + result.stdout[-1000:])
        check_gateways([gw_port], True)
        if session.read_bytes() != original_session:
            raise AssertionError('Refused dynamic reset changed the bot session')
        if not database.is_file():
            raise AssertionError('Refused dynamic reset removed the SQLite database')
        if request(port, 'GET', '/bots/' + uuid)['bot_uuid'] != uuid:
            raise AssertionError('Refused dynamic reset made the bot identity unreadable')
        if request(port, 'GET', '/groups/' + group_id)['id'] != group_id:
            raise AssertionError('Refused dynamic reset made the group unreadable')
        if message['message_id'] not in group_message_ids(port, group_id, session_id):
            raise AssertionError('Refused dynamic reset lost the original group message')
        print('F15: refused dynamic reset for rule profile with stale OpenClaw config; '
              'identity, group, message and DB preserved', flush=True)
    finally:
        (manifest_dir / 'bots.json').write_text(original_manifest)
        if group_id and uuid:
            try:
                request(port, 'DELETE', f'/groups/{group_id}?bot_id={uuid}')
            except AssertionError:
                pass
        cleanup_dynamic(manifest_dir, [profile], env=env, root=isolated_root)
        shutil.rmtree(manifest_dir, ignore_errors=True)
        shutil.rmtree(isolated_root, ignore_errors=True)


def check_dynamic_first_start_rollback(port):
    real_openclaw = shutil.which('openclaw')
    if not real_openclaw:
        raise AssertionError('openclaw not found on PATH for live dynamic rollback test')
    suffix = os.urandom(3).hex()
    first = f'e2e-dyn-first-{suffix}'
    second = f'e2e-dyn-second-{suffix}'
    display_first = f'{first}-bot'
    display_second = f'{second}-bot'
    manifest_dir = Path(tempfile.mkdtemp(prefix='e2e-dyn-f5-'))
    ports = free_ports(2)
    write_dynamic_manifest(manifest_dir, [first, second], [display_first, display_second], ports)
    wrapper_dir = manifest_dir / 'bin'
    wrapper_dir.mkdir()
    wrapper = wrapper_dir / 'openclaw'
    wrapper.write_text(f'''#!/usr/bin/env bash
set -e
if [ "${{E2E_DELAY_MODE:-0}}" = 1 ] && [ "$1" = "--profile" ] && [ "$2" = "${{E2E_DELAY_PROFILE:-}}" ]; then
    (
        trap '' TERM
        echo "$BASHPID" > "$E2E_DELAY_PID_FILE"
        while [ ! -e "$E2E_RELEASE_FILE" ]; do sleep 0.1; done
        exec "{real_openclaw}" "$@"
    ) &
    child=$!
    trap 'kill -TERM "$child" 2>/dev/null || true; exit 0' TERM
    while true; do sleep 0.1; done
fi
exec "{real_openclaw}" "$@"
''')
    wrapper.chmod(0o755)
    release = manifest_dir / 'release'
    pid_file = manifest_dir / 'delayed-child.pid'
    base_env = {'PATH': f'{wrapper_dir}:{os.environ["PATH"]}'}
    delay_env = dict(base_env, E2E_DELAY_MODE='1', E2E_DELAY_PROFILE=second,
                     E2E_RELEASE_FILE=str(release), E2E_DELAY_PID_FILE=str(pid_file))
    profile_root = Path(os.environ['STANDALONE_OPENCLAW_ROOT']) / 'profiles'
    session_first = profile_root / first / '.bcs/session.json'
    session_second = profile_root / second / '.bcs/session.json'
    progress = None
    try:
        result = singlebox('start', 'bots', '--profile-dir', str(manifest_dir), env=delay_env, check=False)
        if result.returncode == 0:
            raise AssertionError('Delayed dynamic gateway start unexpectedly succeeded')
        if not session_first.is_file() or session_second.exists():
            raise AssertionError('First-start rollback did not leave only the registered first Bot')
        first_uuid = json.loads(session_first.read_bytes())['bot_uuid']
        for path in profile_root.glob('.singlebox-bootstrap-*.json'):
            try:
                state = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if state.get('dir') == str(manifest_dir.resolve()):
                progress = path
                break
        if progress is None:
            raise AssertionError('First-start progress was not saved after rollback')
        state = json.loads(progress.read_text())
        if state['bots'][first]['uuid'] != first_uuid or state['bots'][second]['uuid'] is not None:
            raise AssertionError('First-start progress does not match observed identities')
        if not pid_file.is_file():
            raise AssertionError('Delayed gateway child PID was not recorded')
        child_pid = int(pid_file.read_text())
        if process_alive(child_pid):
            raise AssertionError('Rollback left the delayed gateway child alive')
        release.write_text('go')
        time.sleep(0.5)
        if session_second.exists():
            raise AssertionError('Released delayed child wrote a late session after rollback')
        singlebox('start', 'bots', '--profile-dir', str(manifest_dir),
                  env=dict(base_env, E2E_DELAY_MODE='0'))
        if progress.exists():
            raise AssertionError('First-start progress was not cleared after retry')
        if json.loads(session_first.read_bytes())['bot_uuid'] != first_uuid:
            raise AssertionError('Retry changed the already registered first Bot UUID')
        if not session_second.is_file():
            raise AssertionError('Retry did not register the missing second Bot')
        second_uuid = json.loads(session_second.read_bytes())['bot_uuid']
        for name, uuid in ((display_first, first_uuid), (display_second, second_uuid)):
            bot = request(port, 'GET', '/bots/' + uuid)
            if bot['bot_uuid'] != uuid or bot['capabilities']['name'] != name:
                raise AssertionError(f'Retry produced an unexpected identity for {name}')
        print('F5: dynamic first-start rollback reaped the delayed gateway child; '
              'retry registered only the missing Bot', flush=True)
    finally:
        if not release.exists():
            release.write_text('go')
        if pid_file.is_file():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
            except (OSError, ValueError):
                pass
        cleanup_dynamic(manifest_dir, [first, second])
        shutil.rmtree(manifest_dir, ignore_errors=True)


def run_suite(port, seen):
    # Only emit case names and validated IDs, never raw story output or sessions.
    created, removed = Counter(), Counter()
    failed = set()
    current = 'setup'
    with subprocess.Popen(['bash', 'apps/bcs/scripts/e2e-test/e2e.sh'], cwd=ROOT,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors='replace') as proc:
        for line in proc.stdout:
            case = re.search(r'\[(?:stories|edge_permission|register)\] (\w+)$', line)
            if case:
                current = case[1]
                print(f'Running {current}', flush=True)
            if ('✗' in line and 'Failed:' not in line) or 'cleanup failed case=' in line:
                failed.add(current)
            event = EVENT.search(line)
            if event:
                delete, owner, uuid, confirmed = event.groups()
                if bool(delete) != bool(confirmed):
                    failed.add(owner)
                (removed if delete else created)[owner, uuid] += 1
        rc = proc.wait()
    if rc or failed:
        raise AssertionError(f'default E2E rc={rc}, failed={sorted(failed)}, last={current}')
    totals = Counter(owner for owner, _ in created)
    if any(totals[k] != n for k, n in REQUIRED.items()) or created != removed:
        raise AssertionError(f'Missing fixture coverage or cleanup: {created=} {removed=}')
    for (_, uuid), count in created.items():
        if uuid in seen or count != 1:
            raise AssertionError(f'Fixture identity reused: {uuid}')
        request(port, 'GET', '/bots/' + uuid, 404)
        seen.add(uuid)
    print(f'Confirmed GET 404 for {len(created)} fixtures', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--disposable', required=True, action='store_true')
    parser.parse_args()
    for key in ('STANDALONE_OPENCLAW_ROOT', 'STANDALONE_RUNTIME_DIR'):
        if not Path(os.environ[key]).is_absolute() or not Path(os.environ[key]).is_dir():
            parser.error(f'{key} must specify an isolated absolute directory')
    if os.getenv('BOTS_PROFILE_DIR') or urlsplit(os.environ['BCS_E2E_MOCK_BASE_URL']).hostname not in (
            'localhost', '127.0.0.1'):
        parser.error('Expected five default Bots and a loopback Provider/Judge mock')
    port = int(os.getenv('BCS_PORT', '21000'))
    profiles = Path(os.environ['STANDALONE_OPENCLAW_ROOT']) / 'profiles'
    os.environ.update(BCS_API_BASE_URL=f'http://127.0.0.1:{port}', BCS_BOTS_DATA_DIR=str(profiles))
    ports = gateways()
    check_gateways(ports, True)
    before = residents(profiles, port)
    print('Initial resident UUIDs:', before, flush=True)
    seen = set(before.values())
    # A resident driver does not imply that the runner owns all its groups.
    driver = before['ceo']
    gid = request(port, 'POST', '/groups', body=json.dumps({'driver_bot': driver}))['id']
    if not re.fullmatch(r'[A-Za-z0-9_-]+', gid):
        raise AssertionError('Invalid sentinel group ID')
    try:
        check_default_port_mismatch(profiles, port, before, gid)
        for number in (1, 2):
            if number == 2:
                # Keep the BCS process and database alive. Do not clean or reseed.
                for action in ('stop', 'start'):
                    subprocess.run(['bash', 'singlebox/singlebox.sh', '--standalone', action, 'bots'],
                                   cwd=ROOT, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    if action == 'start':
                        ports = gateways()
                    check_gateways(ports, action == 'start')
                    if residents(profiles, port) != before:
                        raise AssertionError(f'Resident identities changed on {action}')
            print(f'Default E2E round {number}', flush=True)
            run_suite(port, seen)
            check_gateways(ports, True)
            if residents(profiles, port) != before:
                raise AssertionError(f'Resident identities changed in round {number}')
            print(f'Round {number}: all five resident UUIDs unchanged', flush=True)
            if request(port, 'GET', '/groups/' + gid)['id'] != gid:
                raise AssertionError('Pre-existing group changed')
            print(f'Round {number}: pre-existing group preserved', flush=True)
        check_dynamic_rule_switch_reset(port)
        check_dynamic_first_start_rollback(port)
        if residents(profiles, port) != before:
            raise AssertionError('Dynamic lifecycle checks changed default resident identities')
        check_gateways(ports, True)
    finally:
        request(port, 'DELETE', f'/groups/{gid}?bot_id={driver}')
        request(port, 'GET', '/groups/' + gid, 404)


if __name__ == '__main__':
    main()
