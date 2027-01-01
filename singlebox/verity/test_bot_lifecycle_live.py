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
import subprocess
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
            'X-Mock-Nick-Name': os.getenv('BCS_MOCK_USER_NICK_NAME', 'admin'),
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
    finally:
        request(port, 'DELETE', f'/groups/{gid}?bot_id={driver}')
        request(port, 'GET', '/groups/' + gid, 404)


if __name__ == '__main__':
    main()
